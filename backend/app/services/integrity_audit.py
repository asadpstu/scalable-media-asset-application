"""Resumable integrity verification for assets that were never checked by the server.

Run with ``python -m app.cli verify-integrity`` (see ``--help`` there). For every
asset with ``integrity_status IS NULL`` that is not deleted:

1. **Claim** it with a session advisory lock, so concurrent runs never hash the same
   asset twice (the other run skips it and reports it as ``skipped_in_progress``).
2. **Check the key belongs to the asset's tenant.** A row pointing at another
   tenant's prefix is never read: it is quarantined as ``foreign_key``.
3. **Hash the stored bytes** of the catalogued version in one streamed pass. Storage
   timeouts and other transient errors are retried with backoff; if they persist the
   asset is left unchecked (``transient``) for the next run. A missing object is
   ``missing``.
4. **Compare** with the expected checksum. The only candidate is the checksum
   recorded on the row, which for legacy assets came from the client, so a match
   proves the stored bytes equal that declaration (``verified``) and a difference is
   quarantined (``mismatch``). With no expected checksum the digest is recorded as a
   ``baselined`` value, reported separately: it is not proof of earlier integrity.
5. **Write once.** The update only applies while the row is still unchecked and at
   the same object version, so a verified row is never overwritten and a re-run is a
   no-op for finished assets. Each outcome is written to the audit log.

``dry_run`` does every read and comparison but writes nothing.
"""
from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy import select, update

from app.core.errors import DependencyUnavailable
from app.core.logging import get_logger
from app.db.session import SessionLocal
from app.infra.storage import StorageService, get_storage, is_not_found
from app.models import Asset, AssetStatus, utc_now
from app.processing.tracking import lock_connection
from app.services.events import audit, invalidate_assets

logger = get_logger(__name__)
QUARANTINED = {"mismatch", "missing", "foreign_key"}


@dataclass
class IntegrityReport:
    dry_run: bool
    examined: int = 0
    verified: int = 0
    baselined: int = 0  # no expected checksum available: digest recorded, not proof
    mismatched: int = 0
    missing: int = 0
    foreign_key: int = 0
    transient: int = 0  # still unchecked; the next run retries them
    skipped_in_progress: int = 0
    manual_investigation: list[dict[str, str]] = field(default_factory=list)
    started_at: str = ""
    finished_at: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _claim_key(asset_id: str) -> int:
    raw = hashlib.sha256(f"integrity-audit:{asset_id}".encode()).digest()[:8]
    return int.from_bytes(raw, byteorder="big", signed=True)


def _is_transient(exc: Exception) -> bool:
    if isinstance(exc, ClientError):
        return not is_not_found(exc) and exc.response.get("Error", {}).get("Code") not in {"AccessDenied", "403"}
    return isinstance(exc, (BotoCoreError, DependencyUnavailable, TimeoutError, ConnectionError))


def _hash(storage: StorageService, asset: Asset, attempts: int, backoff: float) -> tuple[str, int] | str:
    """Digest and size, or the outcome name ``missing`` / ``transient``."""
    for attempt in range(1, attempts + 1):
        try:
            return storage.sha256_object(asset.object_key, asset.bucket, asset.object_version)
        except Exception as exc:
            if is_not_found(exc):
                return "missing"
            if not _is_transient(exc):
                raise
            logger.warning("integrity read failed; retrying",
                           extra={"asset_id": asset.id, "attempt": attempt, "error": type(exc).__name__})
            if attempt < attempts:
                time.sleep(backoff * 2 ** (attempt - 1))
    return "transient"


def _decide(asset: Asset, hashed: tuple[str, int] | str) -> tuple[str, str | None, str]:
    """(outcome, digest, reason)."""
    if isinstance(hashed, str):
        return hashed, None, "object not found in storage" if hashed == "missing" else "storage kept failing"
    digest, size = hashed
    if asset.size_bytes and size != asset.size_bytes:
        return "mismatch", digest, f"stored size {size} differs from catalogued {asset.size_bytes}"
    expected = (asset.checksum_sha256 or "").lower()
    if not expected:
        return "baselined", digest, "no expected checksum: digest recorded as baseline"
    if expected == digest:
        return "verified", digest, "stored bytes match the recorded checksum"
    return "mismatch", digest, "stored bytes do not match the recorded checksum"


def _persist(asset: Asset, outcome: str, digest: str | None, reason: str) -> bool:
    """Record the outcome once; returns False if another writer got there first."""
    values: dict[str, Any] = {"integrity_status": outcome}
    if outcome in {"verified", "baselined"}:
        values.update(checksum_verified_at=utc_now(), checksum_sha256=digest)
    else:
        values.update(status=AssetStatus.FAILED.value, metadata_json={
            **(asset.metadata_json or {}),
            "integrity_error": {"outcome": outcome, "reason": reason, "actual_sha256": digest,
                                "recorded_sha256": asset.checksum_sha256},
        })
    with SessionLocal() as db:
        result = db.execute(
            update(Asset)
            .where(Asset.id == asset.id, Asset.integrity_status.is_(None),
                   Asset.object_version == asset.object_version, Asset.status != AssetStatus.DELETED.value)
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            db.rollback()
            return False
        audit(db, tenant_id=asset.tenant_id, actor_user_id=None, actor="integrity-verifier",
              action=f"asset.integrity_{outcome}", resource_type="asset", resource_id=asset.id,
              details={"reason": reason, "object_version": asset.object_version, "sha256": digest})
        db.commit()
    invalidate_assets(asset.tenant_id, [asset.id])
    return True


def verify_unchecked_assets(
    *,
    tenant_id: str | None = None,
    batch_size: int = 100,
    limit: int | None = None,
    dry_run: bool = False,
    max_attempts: int = 3,
    backoff_seconds: float = 0.5,
    storage: StorageService | None = None,
    progress: Callable[[IntegrityReport], None] | None = None,
) -> IntegrityReport:
    storage = storage or get_storage("worker")
    report = IntegrityReport(dry_run=dry_run, started_at=utc_now().isoformat())
    claims = lock_connection()
    last_id = ""
    try:
        while limit is None or report.examined < limit:
            with SessionLocal() as db:
                query = (select(Asset).where(Asset.integrity_status.is_(None), Asset.status != AssetStatus.DELETED.value,
                                             Asset.id > last_id).order_by(Asset.id).limit(batch_size))
                if tenant_id:
                    query = query.where(Asset.tenant_id == tenant_id)
                batch = list(db.scalars(query))
                db.expunge_all()
            if not batch:
                break
            for asset in batch:
                if limit is not None and report.examined >= limit:
                    break
                last_id = asset.id
                key = _claim_key(asset.id)
                if not claims.exec_driver_sql("SELECT pg_try_advisory_lock(%s)", (key,)).scalar():
                    report.skipped_in_progress += 1
                    continue
                try:
                    report.examined += 1
                    if not asset.object_key.startswith(f"{asset.tenant_id}/") or ".." in asset.object_key.split("/"):
                        outcome, digest, reason = "foreign_key", None, "object key is outside the asset's tenant prefix"
                    else:
                        outcome, digest, reason = _decide(asset, _hash(storage, asset, max_attempts, backoff_seconds))
                    if outcome == "transient":
                        report.transient += 1
                        continue  # left unchecked: the next run retries it
                    if not dry_run and not _persist(asset, outcome, digest, reason):
                        report.skipped_in_progress += 1
                        report.examined -= 1
                        continue
                    counter = {"verified": "verified", "baselined": "baselined", "mismatch": "mismatched",
                               "missing": "missing", "foreign_key": "foreign_key"}[outcome]
                    setattr(report, counter, getattr(report, counter) + 1)
                    if outcome in QUARANTINED:
                        report.manual_investigation.append(
                            {"asset_id": asset.id, "tenant_id": asset.tenant_id, "outcome": outcome, "reason": reason})
                    logger.info("asset integrity checked", extra={
                        "asset_id": asset.id, "tenant_id": asset.tenant_id, "outcome": outcome, "dry_run": dry_run})
                finally:
                    claims.exec_driver_sql("SELECT pg_advisory_unlock(%s)", (key,))
            if progress:
                progress(report)
    finally:
        claims.close()
    report.finished_at = utc_now().isoformat()
    return report
