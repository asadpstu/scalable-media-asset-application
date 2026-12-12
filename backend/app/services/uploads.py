"""Resumable direct-to-S3 multipart uploads (1 KB – 10 GB).

Bytes never pass through the API: the browser PUTs parts to presigned URLs.
The API persists part receipts so uploads resume after refresh, reserves the
declared size against the tenant quota at creation, and finalizes with a
verify-then-commit sequence:

1. reconcile part list with S3 (``ListParts`` is authoritative);
2. mark the session ``finalizing`` (commit) — survives lost responses;
3. ``CompleteMultipartUpload``; on an ambiguous error, ``HEAD`` decides;
4. verify the stored size against the declaration (a declared SHA-256 is kept
   for reproducibility; it is not recomputed from the object);
5. one transaction: asset AVAILABLE + usage corrected + pipeline + outbox.
"""
from __future__ import annotations

import math
import uuid
from datetime import timedelta
from typing import Any

from botocore.exceptions import ClientError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Conflict, DependencyUnavailable, NotFound, ValidationFailed
from app.core.metrics import UPLOAD_BYTES, UPLOAD_FAILURES
from app.db.session import SessionLocal
from app.infra.storage import get_storage
from app.models import Asset, AssetStatus, PipelineExecution, UploadPartRecord, UploadSession, utc_now
from app.models.uploads import UploadStatus
from app.schemas import (
    AssetOut,
    PipelineExecutionOut,
    UploadComplete,
    UploadCompleteResponse,
    UploadCreate,
    UploadCreateResponse,
    UploadPart,
    UploadPartComplete,
    UploadSessionOut,
)

from . import pipelines, tenancy
from .assets import safe_filename
from .auth import Principal
from .events import audit, invalidate_assets, outbox
from .integrity import hash_inline, mismatch

MEGABYTE = 1024 * 1024
S3_MAX_PARTS = 10_000


def adaptive_part_size(size_bytes: int) -> int:
    """Bounded part size that stays well below S3's 10,000-part limit."""
    settings = get_settings()
    if size_bytes <= 512 * MEGABYTE:
        selected = 8 * MEGABYTE
    elif size_bytes <= 2 * 1024 * MEGABYTE:
        selected = 16 * MEGABYTE
    elif size_bytes <= 5 * 1024 * MEGABYTE:
        selected = 32 * MEGABYTE
    else:
        selected = 64 * MEGABYTE
    minimum_for_provider = math.ceil(size_bytes / (S3_MAX_PARTS - 1) / MEGABYTE) * MEGABYTE
    return max(settings.upload_min_part_size_bytes, min(settings.upload_max_part_size_bytes, max(selected, minimum_for_provider)))


def _load(db: Session, principal: Principal, upload_id: str, *, lock: bool = False) -> tuple[UploadSession, Asset]:
    query = select(UploadSession).where(UploadSession.id == upload_id, UploadSession.tenant_id == principal.tenant_id)
    if lock and db.get_bind().dialect.name == "postgresql":
        query = query.with_for_update()
    upload = db.scalar(query)
    if upload is None:
        raise NotFound("Upload not found", code="upload_not_found")
    asset = db.get(Asset, upload.asset_id)
    if asset is None or asset.tenant_id != principal.tenant_id:
        raise NotFound("Upload not found", code="upload_not_found")
    return upload, asset


def session_payload(db: Session, upload: UploadSession, asset: Asset) -> dict[str, Any]:
    completed = list(
        db.scalars(select(UploadPartRecord).where(UploadPartRecord.upload_id == upload.id).order_by(UploadPartRecord.part_number))
    )
    return {
        "upload_id": upload.id,
        "asset_id": asset.id,
        "filename": asset.filename,
        "media_type": asset.media_type,
        "asset_type": asset.asset_type,
        "status": upload.status,
        "size_bytes": upload.declared_size_bytes or asset.size_bytes,
        "processing_profile": upload.processing_profile,
        "processed_clip_mode": upload.processed_clip_mode,
        "frame_extraction_mode": upload.frame_extraction_mode,
        "frame_interval_seconds": upload.frame_interval_seconds,
        "part_size_bytes": upload.part_size_bytes,
        "total_parts": upload.total_parts,
        "completed_parts": [UploadPart(PartNumber=p.part_number, ETag=p.etag, size_bytes=p.size_bytes) for p in completed],
        "progress_percent": int(len(completed) / max(upload.total_parts, 1) * 100),
        "expires_at": upload.expires_at,
        "failure_reason": upload.failure_reason,
        "created_at": upload.created_at,
        "updated_at": upload.updated_at,
    }


def create_upload(db: Session, principal: Principal, request: UploadCreate) -> UploadCreateResponse:
    settings = get_settings()
    storage = get_storage("api")
    tenancy.assert_upload_allowed(db, principal.tenant_id, request.size_bytes)
    tenancy.reserve_storage(db, principal.tenant_id, request.size_bytes)  # atomic quota reservation
    filename = safe_filename(request.filename)
    key = f"{principal.tenant_id}/uploads/{uuid.uuid4()}/{filename}"
    asset = Asset(
        tenant_id=principal.tenant_id,
        asset_type=request.asset_type,
        media_type=request.media_type,
        filename=filename,
        bucket=settings.s3_bucket,
        object_key=key,
        object_version="v1",
        size_bytes=request.size_bytes,
        checksum_sha256=request.checksum_sha256,
        status=AssetStatus.UPLOADING.value,
        metadata_json=request.metadata,
    )
    db.add(asset)
    db.flush()
    metadata = {"tenant-id": principal.tenant_id, "asset-id": asset.id}
    if request.checksum_sha256:
        metadata["sha256"] = request.checksum_sha256.lower()
    provider_upload_id = storage.start_multipart_upload(
        key, request.media_type, cache_control=settings.private_cache_control, metadata=metadata
    )
    part_size = adaptive_part_size(request.size_bytes)
    upload = UploadSession(
        tenant_id=principal.tenant_id,
        asset_id=asset.id,
        provider_upload_id=provider_upload_id,
        declared_size_bytes=request.size_bytes,
        expected_checksum_sha256=request.checksum_sha256,
        processing_profile=request.processing_profile,
        processed_clip_mode=request.processed_clip_mode,
        frame_extraction_mode=request.frame_extraction_mode,
        frame_interval_seconds=request.frame_interval_seconds,
        part_size_bytes=part_size,
        total_parts=max(1, math.ceil(request.size_bytes / part_size)),
        expires_at=utc_now() + timedelta(hours=settings.upload_session_ttl_hours),
    )
    db.add(upload)
    db.flush()
    audit(db, tenant_id=principal.tenant_id, actor_user_id=principal.user_id, action="upload.create",
          resource_type="upload", resource_id=upload.id, details={"asset_id": asset.id, "size_bytes": request.size_bytes})
    try:
        db.commit()
    except Exception:
        storage.abort_multipart_upload(key, provider_upload_id)  # do not leak provider state
        raise
    db.refresh(upload)
    first = range(1, min(upload.total_parts, settings.upload_url_batch_size) + 1)
    return UploadCreateResponse(
        **session_payload(db, upload, asset),
        parts=[{"part_number": n, "url": storage.part_url(key, provider_upload_id, n)} for n in first],
    )


def get_upload(db: Session, principal: Principal, upload_id: str) -> UploadSessionOut:
    upload, asset = _load(db, principal, upload_id)
    return UploadSessionOut(**session_payload(db, upload, asset))


def part_urls(db: Session, principal: Principal, upload_id: str, part_numbers: list[int]) -> dict[str, Any]:
    upload, asset = _load(db, principal, upload_id)
    if upload.status not in {UploadStatus.ACTIVE.value, UploadStatus.PAUSED.value}:
        raise Conflict("Upload is not resumable", code="upload_not_resumable")
    invalid = [n for n in part_numbers if n < 1 or n > upload.total_parts]
    if invalid:
        raise ValidationFailed(f"Invalid part numbers: {invalid[:20]}", code="invalid_part_number")
    done = set(db.scalars(select(UploadPartRecord.part_number).where(UploadPartRecord.upload_id == upload.id)))
    storage = get_storage("api")
    return {
        "parts": [
            {"part_number": n, "url": storage.part_url(asset.object_key, upload.provider_upload_id, n)}
            for n in part_numbers
            if n not in done
        ]
    }


def record_part(db: Session, principal: Principal, upload_id: str, part_number: int, request: UploadPartComplete) -> UploadPart:
    upload, _asset = _load(db, principal, upload_id)
    if upload.status not in {UploadStatus.ACTIVE.value, UploadStatus.PAUSED.value}:
        raise Conflict("Upload no longer accepts parts", code="upload_closed")
    if part_number < 1 or part_number > upload.total_parts:
        raise ValidationFailed("Invalid part number", code="invalid_part_number")
    if part_number < upload.total_parts and request.size_bytes not in {0, upload.part_size_bytes}:
        raise ValidationFailed("Non-final parts must equal the negotiated part size", code="invalid_part_size")
    record = db.scalar(
        select(UploadPartRecord).where(UploadPartRecord.upload_id == upload.id, UploadPartRecord.part_number == part_number)
    )
    if record is None:
        record = UploadPartRecord(upload_id=upload.id, part_number=part_number, etag=request.etag.strip('"'), size_bytes=request.size_bytes)
        db.add(record)
    else:
        record.etag = request.etag.strip('"')
        record.size_bytes = request.size_bytes
    upload.updated_at = utc_now()
    db.commit()
    return UploadPart(PartNumber=record.part_number, ETag=record.etag, size_bytes=record.size_bytes)


def set_paused(db: Session, principal: Principal, upload_id: str, paused: bool) -> UploadSessionOut:
    upload, asset = _load(db, principal, upload_id, lock=True)
    if paused and upload.status == UploadStatus.ACTIVE.value:
        upload.status = UploadStatus.PAUSED.value
    elif not paused and upload.status == UploadStatus.PAUSED.value:
        upload.status = UploadStatus.ACTIVE.value
    elif not paused and upload.status != UploadStatus.ACTIVE.value:
        raise Conflict("Upload cannot be resumed", code="upload_not_resumable")
    db.commit()
    return UploadSessionOut(**session_payload(db, upload, asset))


def _existing_completion(db: Session, asset: Asset) -> UploadCompleteResponse:
    execution = db.scalar(
        select(PipelineExecution).where(PipelineExecution.source_asset_id == asset.id).order_by(PipelineExecution.created_at.desc())
    )
    return UploadCompleteResponse(
        asset=AssetOut.model_validate(asset),
        pipeline_execution=PipelineExecutionOut.model_validate(execution) if execution else None,
    )


def complete_upload(db: Session, principal: Principal, upload_id: str, request: UploadComplete) -> UploadCompleteResponse:
    storage = get_storage("api")
    upload, asset = _load(db, principal, upload_id, lock=True)
    if upload.status == UploadStatus.COMPLETED.value:
        return _existing_completion(db, asset)  # idempotent completion
    if upload.status == UploadStatus.FINALIZING.value:
        object_key, bucket = asset.object_key, asset.bucket
        db.rollback()  # release the row lock: _persist_completion re-locks it in its own transaction
        try:
            provider = storage.head(object_key, bucket)
        except ClientError as exc:
            raise Conflict("Upload finalization is still in progress; retry shortly", code="upload_finalizing") from exc
        digest = hash_inline(storage, object_key, bucket, provider.get("version_id"), int(provider["size_bytes"]))
        return _persist_completion(principal, upload.id, provider, digest)
    if upload.status not in {UploadStatus.ACTIVE.value, UploadStatus.PAUSED.value}:
        raise Conflict(f"Upload cannot be completed from status {upload.status}", code="upload_closed")

    known = {r.part_number: r for r in db.scalars(select(UploadPartRecord).where(UploadPartRecord.upload_id == upload.id))}
    for part in request.parts or []:
        if part.part_number not in known and 1 <= part.part_number <= upload.total_parts:
            record = UploadPartRecord(upload_id=upload.id, part_number=part.part_number, etag=part.etag.strip('"'), size_bytes=part.size_bytes)
            db.add(record)
            known[part.part_number] = record
    if len(known) != upload.total_parts:
        # S3 is authoritative: the browser may have uploaded a part but lost the ack.
        for item in storage.list_uploaded_parts(asset.object_key, upload.provider_upload_id):
            if item["part_number"] not in known:
                record = UploadPartRecord(upload_id=upload.id, **item)
                db.add(record)
                known[item["part_number"]] = record
    if len(known) != upload.total_parts:
        raise Conflict(f"Upload is incomplete: {len(known)} of {upload.total_parts} parts recorded", code="upload_incomplete")

    upload.status = UploadStatus.FINALIZING.value
    asset.status = AssetStatus.VERIFYING.value
    db.commit()
    parts = [{"PartNumber": n, "ETag": r.etag} for n, r in sorted(known.items())]
    try:
        provider = storage.complete_multipart_upload(asset.object_key, upload.provider_upload_id, parts)
    except (ClientError, DependencyUnavailable) as exc:
        try:  # the completion may have succeeded even though the response was lost
            provider = storage.head(asset.object_key, asset.bucket)
        except Exception:
            with SessionLocal() as recovery:
                row = recovery.get(UploadSession, upload.id)
                row_asset = recovery.get(Asset, asset.id)
                if row is not None:
                    row.status = UploadStatus.ACTIVE.value
                if row_asset is not None:
                    row_asset.status = AssetStatus.UPLOADING.value
                recovery.commit()
            UPLOAD_FAILURES.labels("complete_failed").inc()
            raise DependencyUnavailable("Object storage could not finalize the upload", code="storage_unavailable") from exc
    # Hash the stored bytes outside any row lock (a 64 MiB read takes a moment).
    digest = None
    if int(provider.get("size_bytes") or 0) == int(upload.declared_size_bytes or asset.size_bytes):
        digest = hash_inline(storage, asset.object_key, asset.bucket, provider.get("version_id"),
                             int(provider["size_bytes"]))
    return _persist_completion(principal, upload.id, provider, digest)


def _persist_completion(principal: Principal, upload_id: str, provider: dict[str, Any],
                        digest: str | None) -> UploadCompleteResponse:
    """Verify and commit a provider-completed object; enqueue processing.

    The upload row is locked and its state re-checked under the lock, so
    concurrent completion requests produce exactly one COMPLETED transition,
    one processing execution and one outbox event.

    ``digest`` is the server's own SHA-256 of the stored bytes, or ``None`` when the
    object is too large to hash in a request: the asset then stays ``verifying`` and a
    worker hashes it before it can be downloaded.
    """
    execution = None
    with SessionLocal() as db:
        upload = db.scalar(select(UploadSession).where(UploadSession.id == upload_id).with_for_update())
        asset = db.get(Asset, upload.asset_id, with_for_update=True) if upload else None
        if upload is None or asset is None or upload.tenant_id != principal.tenant_id:
            raise NotFound("Upload not found", code="upload_not_found")
        if upload.status == UploadStatus.COMPLETED.value:
            return _existing_completion(db, asset)
        if upload.status != UploadStatus.FINALIZING.value:
            raise Conflict(f"Upload cannot be completed from status {upload.status}", code="upload_closed")
        actual = int(provider.get("size_bytes") or 0)
        declared = int(upload.declared_size_bytes or asset.size_bytes)
        if actual != declared:
            _reject(db, principal, upload, asset, f"size mismatch: declared {declared}, stored {actual}")
            raise Conflict(f"Stored size {actual} does not match the declared {declared} bytes", code="upload_size_mismatch")
        if mismatch(upload.expected_checksum_sha256, digest):
            _reject(db, principal, upload, asset, "checksum mismatch: stored bytes do not hash to the declared SHA-256")
            raise Conflict("Stored bytes do not match the declared SHA-256", code="upload_checksum_mismatch")
        upload.status = UploadStatus.COMPLETED.value
        upload.completed_at = utc_now()
        if digest is not None:
            asset.checksum_sha256 = digest
            asset.checksum_verified_at = utc_now()
            asset.integrity_status = "verified" if upload.expected_checksum_sha256 else "baselined"
            asset.status = AssetStatus.AVAILABLE.value
        else:
            asset.status = AssetStatus.VERIFYING.value  # not downloadable until a worker has hashed it
        asset.size_bytes = actual
        asset.etag = provider.get("etag")
        asset.object_version = str(provider.get("version_id") or "v1")
        audit(db, tenant_id=principal.tenant_id, actor_user_id=principal.user_id, action="upload.complete",
              resource_type="upload", resource_id=upload.id,
              details={"asset_id": asset.id, "size_bytes": actual, "checksum_verified": digest is not None})
        if upload.processing_profile == "upload_only" and digest is None:
            execution = pipelines.create_execution(
                db, principal, asset.id, f"Verify {asset.filename}", "integrity_check", {}, enforce_quota=False,
            )
        elif upload.processing_profile != "upload_only":
            execution = pipelines.create_execution(
                db, principal, asset.id, f"Process {asset.filename}",
                "thumbnail_only" if upload.processing_profile == "thumbnail_only" else "standard_media_ingestion",
                {
                    "processed_clip_mode": upload.processed_clip_mode,
                    "frame_extraction_mode": upload.frame_extraction_mode,
                    "frame_interval_seconds": upload.frame_interval_seconds,
                },
                enforce_quota=False,  # processing of an accepted upload is never refused for concurrency
            )
        outbox(db, principal.tenant_id, "asset", asset.id,
               "asset.available" if digest is not None else "asset.verifying", {"asset_id": asset.id})
        db.commit()
        db.refresh(asset)
        response = UploadCompleteResponse(
            asset=AssetOut.model_validate(asset),
            pipeline_execution=PipelineExecutionOut.model_validate(execution) if execution else None,
        )
        asset_type, asset_id = asset.asset_type, asset.id
    UPLOAD_BYTES.labels(asset_type).inc(response.asset.size_bytes)
    invalidate_assets(principal.tenant_id, [asset_id])
    if execution is not None:
        pipelines.dispatch_now(execution.id)
    return response


def _reject(db: Session, principal: Principal, upload: UploadSession, asset: Asset, reason: str) -> None:
    """Terminal failure: record why, release the reservation once, then remove the object."""
    upload.status = UploadStatus.REJECTED.value
    upload.failure_reason = reason
    asset.status = AssetStatus.FAILED.value
    tenancy.release_storage(db, principal.tenant_id, int(upload.declared_size_bytes or asset.size_bytes))
    audit(db, tenant_id=principal.tenant_id, actor_user_id=principal.user_id, action="upload.reject",
          resource_type="upload", resource_id=upload.id, details={"asset_id": asset.id, "reason": reason})
    db.commit()  # durable state first; deleting the object is best effort (the expiry job sweeps leftovers)
    UPLOAD_FAILURES.labels("rejected").inc()
    try:
        get_storage("api").delete_object(asset.object_key, asset.bucket)
    except Exception:
        UPLOAD_FAILURES.labels("cleanup_failed").inc()


def abort_upload(db: Session, principal: Principal, upload_id: str) -> None:
    upload, asset = _load(db, principal, upload_id, lock=True)
    if upload.status in {UploadStatus.COMPLETED.value, UploadStatus.ABORTED.value, UploadStatus.EXPIRED.value}:
        return
    try:
        get_storage("api").abort_multipart_upload(asset.object_key, upload.provider_upload_id)
    except Exception:
        UPLOAD_FAILURES.labels("abort_failed").inc()  # the expiry job retries the abort
    upload.status = UploadStatus.ABORTED.value
    asset.status = AssetStatus.FAILED.value
    tenancy.release_storage(db, principal.tenant_id, int(upload.declared_size_bytes or 0))
    audit(db, tenant_id=principal.tenant_id, actor_user_id=principal.user_id, action="upload.abort",
          resource_type="upload", resource_id=upload.id, details={"asset_id": asset.id})
    db.commit()
