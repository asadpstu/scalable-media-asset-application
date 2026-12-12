"""Content integrity and object identity (real PostgreSQL, Redis and MinIO).

A SHA-256 sent by a client is a claim. These tests pin that the server hashes the
stored bytes itself before an asset becomes downloadable, for multipart uploads and
for registration, with correct, wrong, missing and malformed checksums, and that
objects too large to hash in a request stay ``verifying`` until a worker hashed them.
"""
from __future__ import annotations

import hashlib
import uuid

import httpx
import pytest


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _upload(ws, data: bytes, checksum: str | None = None, profile: str = "upload_only") -> httpx.Response:
    body = {"filename": "data.bin", "media_type": "application/octet-stream", "asset_type": "raw_file",
            "size_bytes": len(data), "processing_profile": profile}
    if checksum is not None:
        body["checksum_sha256"] = checksum
    created = ws.client.post("/api/v1/uploads", headers=ws.headers, json=body)
    if created.status_code != 201:
        return created
    upload = created.json()
    assert httpx.put(upload["parts"][0]["url"], content=data).status_code == 200
    return ws.client.post(f"/api/v1/uploads/{upload['upload_id']}/complete", headers=ws.headers, json={})


def _register(ws, data: bytes, checksum: str | None = None) -> httpx.Response:
    body = {"asset_type": "raw_file", "media_type": "application/octet-stream", "filename": "r.bin",
            "object_key": ws.put_object("r.bin", data), "size_bytes": len(data)}
    if checksum is not None:
        body["checksum_sha256"] = checksum
    return ws.client.post("/api/v1/assets", headers=ws.headers, json=body)


def _usage(ws) -> int:
    return ws.client.get("/api/v1/tenant/usage", headers=ws.headers).json()["storage_bytes"]


# --- multipart upload ------------------------------------------------------
def test_upload_with_correct_checksum_is_verified(admin) -> None:
    data = b"verified bytes " * 100
    done = _upload(admin, data, _sha(data))
    assert done.status_code == 200, done.text
    asset = done.json()["asset"]
    assert asset["status"] == "available"
    assert asset["checksum_sha256"] == _sha(data) and asset["checksum_verified_at"]


def test_upload_with_wrong_checksum_is_rejected_and_cleaned_up(admin) -> None:
    data = b"actual bytes " * 100
    done = _upload(admin, data, _sha(b"something else"))
    assert done.status_code == 409 and done.json()["code"] == "upload_checksum_mismatch"
    assert _usage(admin) == 0, "the reservation must be released"
    listed = admin.client.get("/api/v1/assets", headers=admin.headers).json()["items"]
    assert all(item["status"] != "available" for item in listed)


def test_upload_without_checksum_records_the_servers_own_digest(admin) -> None:
    data = b"no checksum declared"
    asset = _upload(admin, data).json()["asset"]
    assert asset["status"] == "available"
    assert asset["checksum_sha256"] == _sha(data) and asset["checksum_verified_at"]


@pytest.mark.parametrize("bad", ["abc", "z" * 64, "0" * 63, "0" * 65])
def test_upload_with_malformed_checksum_is_refused_before_any_storage(admin, bad: str) -> None:
    refused = _upload(admin, b"x", bad)
    assert refused.status_code == 422
    assert _usage(admin) == 0


def test_client_declared_object_metadata_is_not_treated_as_a_checksum(admin) -> None:
    from app.infra.storage import get_storage

    key = admin.tenant_id + f"/test/{uuid.uuid4().hex}/m.bin"
    get_storage("api").put_bytes(key, b"bytes", "application/octet-stream", {"sha256": "f" * 64})
    assert "checksum_sha256" not in get_storage("api").head(key)


# --- registration ------------------------------------------------------------
def test_registration_verifies_checksums(admin) -> None:
    data = b"registered content"
    good = _register(admin, data, _sha(data))
    assert good.status_code == 201 and good.json()["checksum_verified_at"]

    wrong = _register(admin, data, _sha(b"other"))
    assert wrong.status_code == 409 and wrong.json()["code"] == "checksum_mismatch"

    missing = _register(admin, data)
    assert missing.status_code == 201 and missing.json()["checksum_sha256"] == _sha(data)

    malformed = _register(admin, data, "not-a-digest")
    assert malformed.status_code == 422
    assert _usage(admin) == 2 * len(data), "only the two accepted registrations hold storage"


# --- objects too large to hash in the request -------------------------------
@pytest.fixture()
def tiny_inline_limit(monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "checksum_inline_max_bytes", 8)


def _run(execution_id: str) -> None:
    from app.processing.pipeline import run_locked

    try:
        run_locked(execution_id)
    except Exception:
        pass  # a failed run is asserted through the asset state


def test_large_upload_is_not_downloadable_until_a_worker_verified_it(admin, tiny_inline_limit) -> None:
    data = b"large enough to defer " * 10
    done = _upload(admin, data, _sha(data))
    assert done.status_code == 200, done.text
    asset, execution = done.json()["asset"], done.json()["pipeline_execution"]
    assert asset["status"] == "verifying" and asset["checksum_verified_at"] is None
    assert execution and execution["pipeline_type"] == "integrity_check"
    blocked = admin.client.get(f"/api/v1/assets/{asset['id']}/download", headers=admin.headers)
    assert blocked.status_code == 409 and blocked.json()["code"] == "asset_not_available"

    _run(execution["id"])
    verified = admin.client.get(f"/api/v1/assets/{asset['id']}", headers=admin.headers).json()
    assert verified["status"] == "available" and verified["checksum_verified_at"]
    assert admin.client.get(f"/api/v1/assets/{asset['id']}/download", headers=admin.headers).status_code == 200


def test_large_registration_with_a_wrong_checksum_never_becomes_available(admin, tiny_inline_limit) -> None:
    data = b"bytes that will not match " * 10
    created = _register(admin, data, _sha(b"a different file"))
    assert created.status_code == 201 and created.json()["status"] == "verifying"
    runs = [run for run in admin.client.get("/api/v1/pipeline-executions", headers=admin.headers).json()
            if run["source_asset_id"] == created.json()["id"]]
    assert runs and runs[0]["pipeline_type"] == "integrity_check"

    _run(runs[0]["id"])
    after = admin.client.get(f"/api/v1/assets/{created.json()['id']}", headers=admin.headers).json()
    assert after["status"] == "failed", "corrupt bytes must stay unavailable after the failed run"
    assert after["checksum_verified_at"] is None


# --- object version identity -------------------------------------------------
def test_reads_are_pinned_to_the_catalogued_version(admin) -> None:
    from app.infra.storage import get_storage

    storage = get_storage("api")
    try:
        storage.client.put_bucket_versioning(Bucket=storage.bucket,
                                             VersioningConfiguration={"Status": "Enabled"})
    except Exception as exc:  # pragma: no cover - single-drive MinIO without versioning
        pytest.skip(f"object store has no versioning: {exc}")
    try:
        key = f"{admin.tenant_id}/test/{uuid.uuid4().hex}/v.bin"
        first = storage.put_bytes(key, b"version one", "application/octet-stream")
        registered = admin.client.post("/api/v1/assets", headers=admin.headers, json={
            "asset_type": "raw_file", "media_type": "application/octet-stream", "filename": "v.bin",
            "object_key": key, "size_bytes": 11, "object_version": first["version_id"]})
        assert registered.status_code == 201, registered.text
        storage.put_bytes(key, b"VERSION TWO!", "application/octet-stream")  # key overwritten later

        asset_id = registered.json()["id"]
        content = admin.client.get(f"/api/v1/assets/{asset_id}/content", headers=admin.headers)
        assert content.status_code == 200 and content.content == b"version one"
        presigned = storage.download_url(key, "v.bin", version=first["version_id"])
        assert f"versionId={first['version_id']}" in presigned
        assert httpx.get(presigned.replace("localhost:9000", storage.client.meta.endpoint_url.split("//")[1])
                         ).content == b"version one"
    finally:
        storage.client.put_bucket_versioning(Bucket=storage.bucket,
                                             VersioningConfiguration={"Status": "Suspended"})


def test_unversioned_markers_add_no_version_parameter() -> None:
    from app.infra.storage import version_args

    assert version_args(None) == {} and version_args("v1") == {} and version_args("null") == {}
    assert version_args("3HL4kqtJlcpXroDTDmJ") == {"VersionId": "3HL4kqtJlcpXroDTDmJ"}
