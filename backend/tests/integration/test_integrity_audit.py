"""Legacy asset integrity verification (real PostgreSQL and MinIO).

Storage *timeouts* are injected by wrapping the real storage service (the bytes still
come from MinIO); everything else runs against the real services.
"""
from __future__ import annotations

import hashlib
import threading
import uuid

import pytest
from botocore.exceptions import ReadTimeoutError
from sqlalchemy import func, select


def _legacy(ws, data: bytes | None, *, declared: str | None = None, key: str | None = None,
            size: int | None = None) -> str:
    """An asset as the old code stored it: AVAILABLE, never checked by the server."""
    from app.db.session import SessionLocal
    from app.infra.storage import get_storage
    from app.models import Asset

    storage = get_storage("api")
    key = key or f"{ws.tenant_id}/legacy/{uuid.uuid4().hex}/f.bin"
    if data is not None:
        storage.put_bytes(key, data, "application/octet-stream")
    with SessionLocal() as db:
        row = Asset(tenant_id=ws.tenant_id, asset_type="raw_file", media_type="application/octet-stream",
                    filename="f.bin", bucket=storage.bucket, object_key=key, object_version="v1",
                    size_bytes=size if size is not None else len(data or b""), checksum_sha256=declared,
                    status="available", metadata_json={})
        db.add(row)
        db.commit()
        return row.id


def _row(asset_id: str):
    from app.db.session import SessionLocal
    from app.models import Asset

    with SessionLocal() as db:
        row = db.get(Asset, asset_id)
        db.expunge(row)
        return row


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class FlakyStorage:
    """Real storage whose first ``failures`` reads time out."""

    def __init__(self, failures: int) -> None:
        from app.infra.storage import get_storage

        self.real, self.failures, self.calls = get_storage("worker"), failures, 0

    def sha256_object(self, *args, **kwargs):
        self.calls += 1
        if self.calls <= self.failures:
            raise ReadTimeoutError(endpoint_url="http://test-minio:9000")
        return self.real.sha256_object(*args, **kwargs)


def _run(**kwargs):
    from app.services.integrity_audit import verify_unchecked_assets

    return verify_unchecked_assets(backoff_seconds=0, **kwargs)


def test_outcomes_are_classified_and_persisted(admin) -> None:
    good = _legacy(admin, b"intact bytes", declared=_sha(b"intact bytes"))
    wrong = _legacy(admin, b"changed bytes", declared=_sha(b"original bytes"))
    undeclared = _legacy(admin, b"no expectation")
    missing = _legacy(admin, None, declared="a" * 64, size=5)
    report = _run(tenant_id=admin.tenant_id)
    assert (report.examined, report.verified, report.mismatched, report.baselined, report.missing) == (4, 1, 1, 1, 1)
    assert {item["asset_id"] for item in report.manual_investigation} == {wrong, missing}

    assert _row(good).integrity_status == "verified" and _row(good).checksum_verified_at
    assert _row(undeclared).integrity_status == "baselined"
    assert _row(undeclared).checksum_sha256 == _sha(b"no expectation")
    for quarantined, outcome in ((wrong, "mismatch"), (missing, "missing")):
        row = _row(quarantined)
        assert row.integrity_status == outcome and row.status == "failed" and row.checksum_verified_at is None
    blocked = admin.client.get(f"/api/v1/assets/{wrong}/download", headers=admin.headers)
    assert blocked.status_code == 409, "a quarantined asset must not be served"


def test_dry_run_writes_nothing(admin) -> None:
    from app.db.session import SessionLocal
    from app.models import AuditEvent

    asset = _legacy(admin, b"bytes", declared=_sha(b"other"))
    with SessionLocal() as db:
        before = db.scalar(select(func.count()).select_from(AuditEvent))
    report = _run(tenant_id=admin.tenant_id, dry_run=True)
    assert report.mismatched == 1 and report.dry_run
    assert _row(asset).integrity_status is None and _row(asset).status == "available"
    with SessionLocal() as db:
        assert db.scalar(select(func.count()).select_from(AuditEvent)) == before


def test_storage_timeouts_are_retried_then_left_for_the_next_run(admin) -> None:
    asset = _legacy(admin, b"slow store", declared=_sha(b"slow store"))
    stubborn = FlakyStorage(failures=10)
    first = _run(tenant_id=admin.tenant_id, storage=stubborn, max_attempts=3)
    assert first.transient == 1 and stubborn.calls == 3 and first.verified == 0
    assert _row(asset).integrity_status is None, "a transient failure must not be recorded as an outcome"

    recovering = FlakyStorage(failures=1)
    second = _run(tenant_id=admin.tenant_id, storage=recovering, max_attempts=3)
    assert second.verified == 1 and recovering.calls == 2
    assert _row(asset).integrity_status == "verified"


def test_reruns_are_idempotent_and_never_touch_verified_assets(admin) -> None:
    asset = _legacy(admin, b"once", declared=_sha(b"once"))
    assert _run(tenant_id=admin.tenant_id).verified == 1
    verified_at = _row(asset).checksum_verified_at
    again = _run(tenant_id=admin.tenant_id)
    assert again.examined == 0
    assert _row(asset).checksum_verified_at == verified_at


def test_partial_run_resumes_where_it_stopped(admin) -> None:
    ids = [_legacy(admin, f"item {n}".encode(), declared=_sha(f"item {n}".encode())) for n in range(5)]
    first = _run(tenant_id=admin.tenant_id, limit=2, batch_size=2)
    assert first.examined == 2
    rest = _run(tenant_id=admin.tenant_id, batch_size=2)
    assert rest.examined == 3 and rest.verified == 3
    assert all(_row(i).integrity_status == "verified" for i in ids)


def test_concurrent_runs_verify_each_asset_exactly_once(admin) -> None:
    from app.db.session import SessionLocal
    from app.models import AuditEvent

    ids = [_legacy(admin, f"race {n}".encode(), declared=_sha(f"race {n}".encode())) for n in range(12)]
    reports = []
    threads = [threading.Thread(target=lambda: reports.append(_run(tenant_id=admin.tenant_id, batch_size=3)))
               for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(r.verified for r in reports) == 12
    with SessionLocal() as db:
        audited = db.scalar(select(func.count()).select_from(AuditEvent).where(
            AuditEvent.action == "asset.integrity_verified", AuditEvent.resource_id.in_(ids)))
    assert audited == 12, "each asset is verified and audited exactly once"


def test_cross_tenant_keys_are_never_read(admin, make_tenant) -> None:
    other = make_tenant()
    victim_key = f"{other.tenant_id}/private/{uuid.uuid4().hex}/secret.bin"
    from app.infra.storage import get_storage

    get_storage("api").put_bytes(victim_key, b"another tenant's bytes", "application/octet-stream")
    rogue = _legacy(admin, None, key=victim_key, size=22)
    reads = FlakyStorage(failures=0)
    report = _run(tenant_id=admin.tenant_id, storage=reads)
    assert report.foreign_key == 1 and reads.calls == 0, "another tenant's object must not even be read"
    assert _row(rogue).integrity_status == "foreign_key" and _row(rogue).status == "failed"

    scoped = _legacy(other, b"theirs", declared=_sha(b"theirs"))
    assert _run(tenant_id=admin.tenant_id).examined == 0, "a tenant-scoped run touches only that tenant"
    assert _row(scoped).integrity_status is None


@pytest.mark.parametrize("code", [0, 1, 3])
def test_cli_exit_codes_and_report(admin, tmp_path, code: int, monkeypatch) -> None:
    import json

    from app.cli.__main__ import verify_integrity
    from app.services import integrity_audit

    if code == 1:
        _legacy(admin, b"x", declared=_sha(b"y"))
    elif code == 3:
        _legacy(admin, b"z", declared=_sha(b"z"))
        monkeypatch.setattr(integrity_audit, "get_storage", lambda profile: FlakyStorage(failures=99))
        monkeypatch.setattr(integrity_audit.time, "sleep", lambda seconds: None)
    else:
        _legacy(admin, b"fine", declared=_sha(b"fine"))
    path = tmp_path / "report.json"
    assert verify_integrity(["--tenant", admin.tenant_id, "--report", str(path)]) == code
    body = json.loads(path.read_text())
    assert {"examined", "verified", "mismatched", "missing", "baselined", "transient",
            "manual_investigation"} <= body.keys()
