"""Durable registration of derived assets and their lineage.

Each derived object is uploaded first, then registered in ONE transaction that
sets the asset AVAILABLE, links it to its producing transformation (edges +
closure rows), accounts its bytes against the tenant quota and writes the
``asset.available`` outbox event. Object keys are deterministic per execution,
so a retried attempt reuses rows and overwrites the same objects.
"""
from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import QuotaExceeded
from app.db.session import SessionLocal
from app.infra.storage import get_storage
from app.models import Asset, AssetStatus, PipelineExecution, Transformation, TransformationOutput, utc_now
from app.services import lineage as lineage_service
from app.services import tenancy
from app.services.events import invalidate_assets, outbox

from .errors import MediaProcessingError
from .frames import FrameArtifact
from .toolchain import sha256_file
from .tracking import update_job

logger = logging.getLogger(__name__)

settings = get_settings()
storage = get_storage("worker")


def invalidate_asset_cache(tenant_id: str, asset_ids: list[str]) -> None:
    """Invalidate per-asset caches and the tenant lineage generation."""
    invalidate_assets(tenant_id, asset_ids, lineage_changed=True)


def _transformation_for(
    db: Session, execution: PipelineExecution, transformation_type: str, version: str, parameters: dict[str, Any],
    *, output_asset_id: str | None = None,
) -> Transformation:
    """Find this execution's transformation (retry-safe) or create it."""
    query = select(Transformation).where(
        Transformation.execution_id == execution.id, Transformation.transformation_type == transformation_type
    )
    if output_asset_id is not None:
        query = query.join(TransformationOutput, TransformationOutput.transformation_id == Transformation.id).where(
            TransformationOutput.asset_id == output_asset_id
        )
    transformation = db.scalar(query.limit(1))
    if transformation is None:
        transformation = Transformation(
            tenant_id=execution.tenant_id,
            transformation_type=transformation_type,
            transformation_version=version,
            parameters=parameters,
            code_version=settings.code_version,
            container_image=settings.container_image,
            execution_id=execution.id,
        )
        db.add(transformation)
        db.flush()
    else:
        transformation.parameters = parameters
        transformation.code_version = settings.code_version
        transformation.container_image = settings.container_image
    return transformation


def _account(db: Session, tenant_id: str, previous_bytes: int, new_bytes: int) -> None:
    try:
        tenancy.adjust_storage(db, tenant_id, new_bytes - previous_bytes)
    except QuotaExceeded as exc:
        raise MediaProcessingError("Derived outputs would exceed the tenant storage quota") from exc


def create_pending_asset(
    tenant_id: str,
    asset_type: str,
    media_type: str,
    filename: str,
    object_key: str,
    metadata: dict[str, Any],
    visibility: str = "private",
) -> Asset:
    """Persist or reuse a deterministic processing output record.

    Object keys are deterministic within one pipeline execution. Reusing the
    existing row makes Celery retries safe after a stage has already written
    some outputs, while the unique object-location constraint still prevents
    accidental duplicates from concurrent writers.
    """
    with SessionLocal() as db:
        asset = db.scalar(
            select(Asset).where(
                Asset.tenant_id == tenant_id,
                Asset.bucket == storage.bucket,
                Asset.object_key == object_key,  # derived keys are unique per output; any version
            )
        )
        if asset is None:
            asset = Asset(
                tenant_id=tenant_id,
                asset_type=asset_type,
                media_type=media_type,
                filename=filename,
                bucket=storage.bucket,
                object_key=object_key,
                object_version="v1",
                status=AssetStatus.PROCESSING.value,
                visibility=visibility,
                metadata_json=metadata,
            )
            db.add(asset)
        else:
            asset.asset_type = asset_type
            asset.media_type = media_type
            asset.filename = filename
            asset.status = AssetStatus.PROCESSING.value
            asset.metadata_json = metadata
        db.commit()
        db.refresh(asset)
        return asset


def finalize_derived_asset(
    asset_id: str,
    path: Path,
    source_asset_ids: list[str],
    transformation_type: str,
    parameters: dict[str, Any],
    execution_id: str,
    input_roles: list[str] | None = None,
) -> Asset:
    """Upload a derived object, then atomically register metadata and lineage."""
    with SessionLocal() as db:
        asset = db.get(Asset, asset_id)
        if asset is None or db.get(PipelineExecution, execution_id) is None:
            raise MediaProcessingError("Derived asset or execution disappeared")
        object_key, media_type = asset.object_key, asset.media_type

    try:
        provider = storage.upload_file(
            path, object_key, media_type,
            metadata={"source-execution-id": execution_id},
            cache_control=settings.immutable_cache_control,
        )
    except Exception:
        with SessionLocal() as db:
            failed = db.get(Asset, asset_id)
            if failed:
                failed.status = AssetStatus.FAILED.value
                db.commit()
        raise

    checksum = sha256_file(path)
    size_bytes = path.stat().st_size
    with SessionLocal() as db:
        asset = db.get(Asset, asset_id)
        execution = db.get(PipelineExecution, execution_id)
        if asset is None or execution is None:
            raise MediaProcessingError("Derived asset or execution disappeared")
        _account(db, asset.tenant_id, int(asset.size_bytes or 0), size_bytes)
        asset.size_bytes = size_bytes
        asset.checksum_sha256 = checksum
        asset.checksum_verified_at = utc_now()  # hashed from the exact file this worker uploaded
        asset.integrity_status = "verified"
        asset.etag = provider.get("etag")
        asset.object_version = str(provider.get("version_id") or "v1")
        asset.status = AssetStatus.AVAILABLE.value

        transformation = _transformation_for(
            db, execution, transformation_type, "1.0.0", parameters, output_asset_id=asset.id
        )
        roles = input_roles or ["source"] * len(source_asset_ids)
        lineage_service.link(
            db,
            transformation,
            [lineage_service.EdgeRef(sid, roles[i], i) for i, sid in enumerate(source_asset_ids)],
            [lineage_service.EdgeRef(asset.id, "derived", 0)],
        )
        if asset.asset_type == "thumbnail" and execution.source_asset_id:
            source = db.get(Asset, execution.source_asset_id)
            if source is not None:
                source.preview_asset_id = asset.id  # denormalized: lists need no traversal
        outbox(db, asset.tenant_id, "asset", asset.id, "asset.available",
               {"asset_id": asset.id, "transformation_id": transformation.id})
        tenant_id = asset.tenant_id
        db.commit()
        db.refresh(asset)
    invalidate_asset_cache(tenant_id, [asset.id, *source_asset_ids])
    return asset


def new_output(
    execution: PipelineExecution,
    source: Asset,
    work: Path,
    filename: str,
    asset_type: str,
    media_type: str,
    metadata: dict[str, Any],
) -> Asset:
    key = f"{execution.tenant_id}/derived/{source.id}/{execution.id}/{filename}"
    return create_pending_asset(
        execution.tenant_id,
        asset_type,
        media_type,
        filename,
        key,
        {**metadata, "source_asset_id": source.id, "pipeline_execution_id": execution.id},
        visibility=source.visibility,  # a derivative is never more visible than its source
    )



def prepare_frame_assets(
    execution: PipelineExecution,
    source: Asset,
    artifacts: list[FrameArtifact],
) -> list[tuple[FrameArtifact, str, str]]:
    """Create/reuse deterministic pending rows in bounded database batches."""
    prepared: list[tuple[FrameArtifact, str, str]] = []
    batch_size = max(1, settings.processing_frame_batch_size)
    for offset in range(0, len(artifacts), batch_size):
        batch = artifacts[offset : offset + batch_size]
        keys = [
            f"{execution.tenant_id}/derived/{source.id}/{execution.id}/{item.path.name}"
            for item in batch
        ]
        with SessionLocal() as db:
            existing = {
                row.object_key: row
                for row in db.scalars(
                    select(Asset).where(
                        Asset.tenant_id == execution.tenant_id,
                        Asset.bucket == storage.bucket,
                        Asset.object_key.in_(keys),
                    )
                )
            }
            rows: list[tuple[FrameArtifact, Asset]] = []
            for item, key in zip(batch, keys, strict=True):
                metadata = {
                    "source_asset_id": source.id,
                    "pipeline_execution_id": execution.id,
                    "frame_index": item.frame_index,
                    "timestamp_seconds": item.timestamp_seconds,
                    "timestamp_is_estimated": item.timestamp_is_estimated,
                }
                asset = existing.get(key)
                if asset is None:
                    asset = Asset(
                        tenant_id=execution.tenant_id,
                        asset_type="extracted_frame",
                        media_type="image/jpeg",
                        filename=item.path.name,
                        bucket=storage.bucket,
                        object_key=key,
                        object_version="v1",
                        status=AssetStatus.PROCESSING.value,
                        visibility=source.visibility,
                        metadata_json=metadata,
                    )
                    db.add(asset)
                else:
                    asset.status = AssetStatus.PROCESSING.value
                    asset.metadata_json = metadata
                    asset.filename = item.path.name
                rows.append((item, asset))
            db.flush()
            prepared.extend((item, asset.id, asset.object_key) for item, asset in rows)
            db.commit()
    return prepared


def finalize_frame_assets(
    execution: PipelineExecution,
    source: Asset,
    artifacts: list[FrameArtifact],
    policy_summary: dict[str, Any],
    job_id: str,
) -> list[Asset]:
    """Upload and register frames in bounded, retry-safe batches.

    One ``extract_frames`` transformation has many output edges (semantically
    one operation, not one transformation row per frame). Each committed batch
    is durable; retries reuse deterministic rows and object keys.
    """
    prepared = prepare_frame_assets(execution, source, artifacts)
    batch_size = max(1, settings.processing_frame_batch_size)
    finalized: list[Asset] = []
    for offset in range(0, len(prepared), batch_size):
        batch = prepared[offset : offset + batch_size]
        uploaded: dict[str, dict[str, Any]] = {}

        def upload_one(item: tuple[FrameArtifact, str, str]) -> tuple[str, dict[str, Any]]:
            artifact, asset_id, object_key = item
            provider = storage.upload_file(
                artifact.path, object_key, "image/jpeg",
                metadata={"source-execution-id": execution.id, "frame-index": str(artifact.frame_index)},
                cache_control=settings.immutable_cache_control,
            )
            return asset_id, {
                "provider": provider,
                "size_bytes": artifact.path.stat().st_size,
                "checksum": sha256_file(artifact.path),
                "object_key": object_key,
            }

        def discard(uploaded: dict[str, dict[str, Any]], batch: list[tuple[FrameArtifact, str, str]]) -> None:
            for result in uploaded.values():
                try:
                    storage.delete_object(result["object_key"])
                except Exception:  # best effort: orphan sweeps catch leftovers
                    logger.warning("frame cleanup failed", extra={"object_key": result["object_key"]})
            with SessionLocal() as cleanup:
                for _, asset_id, _ in batch:
                    row = cleanup.get(Asset, asset_id)
                    if row:
                        row.status = AssetStatus.FAILED.value
                cleanup.commit()

        try:
            with ThreadPoolExecutor(max_workers=max(1, settings.processing_frame_upload_concurrency)) as pool:
                for future in as_completed([pool.submit(upload_one, item) for item in batch]):
                    asset_id, result = future.result()
                    uploaded[asset_id] = result
        except Exception:
            discard(uploaded, batch)
            raise

        try:
            with SessionLocal() as db:
                rows = {row.id: row for row in db.scalars(select(Asset).where(Asset.id.in_(list(uploaded))))}
                previous = sum(int(rows[a].size_bytes or 0) for a in uploaded if a in rows)
                _account(db, execution.tenant_id, previous, sum(int(r["size_bytes"]) for r in uploaded.values()))
                transformation = _transformation_for(db, execution, "extract_frames", "2.0.0", policy_summary)
                lineage_service.link(
                    db,
                    transformation,
                    [lineage_service.EdgeRef(source.id, "source_video", 0)],
                    [lineage_service.EdgeRef(asset_id, "frame", artifact.frame_index - 1) for artifact, asset_id, _ in batch],
                )
                batch_assets: list[Asset] = []
                for _artifact, asset_id, _ in batch:
                    asset = rows.get(asset_id)
                    if asset is None:
                        raise MediaProcessingError("Prepared frame asset disappeared")
                    result = uploaded[asset_id]
                    asset.size_bytes = int(result["size_bytes"])
                    asset.checksum_sha256 = str(result["checksum"])
                    asset.checksum_verified_at = utc_now()
                    asset.integrity_status = "verified"
                    asset.etag = result["provider"].get("etag")
                    asset.object_version = str(result["provider"].get("version_id") or "v1")
                    asset.status = AssetStatus.AVAILABLE.value
                    outbox(db, asset.tenant_id, "asset", asset.id, "asset.available",
                           {"asset_id": asset.id, "transformation_id": transformation.id})
                    batch_assets.append(asset)
                db.commit()
                for asset in batch_assets:
                    db.refresh(asset)
                finalized.extend(batch_assets)
        except MediaProcessingError:
            discard(uploaded, batch)
            raise

        invalidate_asset_cache(execution.tenant_id, [source.id, *[asset.id for asset in finalized[-len(batch):]]])
        update_job(
            job_id,
            min(95, int(len(finalized) / max(len(prepared), 1) * 95)),
            {
                "frame_count": len(finalized),
                "frame_asset_ids_preview": [asset.id for asset in finalized[-10:]],
                "frame_policy": policy_summary,
            },
        )
    return finalized
