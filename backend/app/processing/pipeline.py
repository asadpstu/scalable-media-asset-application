"""Pipeline orchestration: verification → per-media stages → indexing → finalize.

Runs inside a Celery worker. Exactly one attempt runs per execution at a time
(PostgreSQL session advisory lock); every state transition is durable and
emitted as a job event that the console streams live.
"""
from __future__ import annotations

import errno
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from botocore.exceptions import BotoCoreError, ClientError
from PIL import Image, ImageOps
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.core.config import get_settings
from app.core.errors import DependencyUnavailable, PermanentProcessingError, TransientProcessingError
from app.core.metrics import FRAME_ASSETS_CREATED, FRAME_EXTRACTION_REJECTIONS, PIPELINE_ACTIVE, PIPELINE_EXECUTIONS
from app.db.session import SessionLocal
from app.infra.search import get_search
from app.models import Asset, AssetStatus, JobStatus, PipelineExecution, utc_now
from app.services import tenancy
from app.services.events import outbox

from .errors import MediaProcessingError, PipelineCancelled
from .frames import FrameArtifact, extract_frames_for_policy, sample_frame_set
from .persistence import finalize_derived_asset, finalize_frame_assets, invalidate_asset_cache, new_output, storage
from .renditions import render_derived_images, render_timeline
from .toolchain import create_processed_clip, probe_media, processed_clip_spec, save_json_report, sha256_file
from .tracking import check_cancel, emit_event, execution_lock, run_stage, update_job
from .workload import ReservationLost, Workload, WorkloadAborted, current_workload

settings = get_settings()

TRANSIENT_ERRORS = (DependencyUnavailable, OperationalError, BotoCoreError, ClientError, ConnectionError, TimeoutError)


def classify(exc: BaseException) -> str:
    """'permanent' (never retry), 'transient' (retry with backoff) or 'cancelled'."""
    if isinstance(exc, (PipelineCancelled, WorkloadAborted)):
        return "cancelled"
    if isinstance(exc, TransientProcessingError) or (
        isinstance(exc, OSError) and exc.errno in (errno.ENOSPC, errno.EDQUOT)
    ):
        return "transient"  # e.g. a full scratch disk: the space is freed and the job retried
    if isinstance(exc, (PermanentProcessingError, subprocess.TimeoutExpired, ValueError, OSError)) and not isinstance(
        exc, TRANSIENT_ERRORS
    ):
        return "permanent"
    if isinstance(exc, TRANSIENT_ERRORS):
        return "transient"
    return "transient"


def update_source(asset_id: str, change: Callable[[Asset], None]) -> None:
    """Apply a change to the source asset with the same guarantees as an API update.

    The outbox event (search re-index) commits with the change, and the cached
    copy is dropped after commit, so PostgreSQL, the cache and search converge.
    """
    with SessionLocal() as db:
        row = db.get(Asset, asset_id)
        if row is None:
            return
        change(row)
        outbox(db, row.tenant_id, "asset", row.id, "asset.updated", {"asset_id": row.id})
        tenant_id = row.tenant_id
        db.commit()
    invalidate_asset_cache(tenant_id, [asset_id])


def restore_source_status(source: Asset) -> None:
    """Settle the source after a run: verified bytes become AVAILABLE again; unverified
    bytes stay VERIFYING (a retry or integrity check can still verify them); FAILED
    (corrupt) and legacy AVAILABLE rows are left exactly as they are."""
    if source.status in {AssetStatus.VERIFYING.value, AssetStatus.PROCESSING.value}:
        source.status = (
            AssetStatus.AVAILABLE.value if source.checksum_verified_at is not None else AssetStatus.VERIFYING.value
        )


def _mark_corrupt(row: Asset, declared: str, actual: str) -> None:
    row.status = AssetStatus.FAILED.value
    row.integrity_status = "mismatch"
    row.metadata_json = {**(row.metadata_json or {}), "integrity_error": {"declared_sha256": declared, "actual_sha256": actual}}


def process_video(
    execution: PipelineExecution,
    source: Asset,
    source_path: str | Path,
    work: Path,
) -> list[Asset]:
    outputs: list[Asset] = []

    with run_stage(execution.id, "metadata_extraction", {"asset_id": source.id}) as job:
        metadata = probe_media(source_path)
        video_info = metadata.get("video") or {}
        enforce_pixel_limit(int(video_info.get("width") or 0), int(video_info.get("height") or 0),
                            settings.processing_max_video_pixels, "Video frame")
        source_duration = float(metadata.get("duration_seconds") or 0)
        duration = source_duration
        update_source(source.id, lambda row: setattr(row, "metadata_json", {**(row.metadata_json or {}), **metadata}))
        report_path = work / "media-metadata.json"
        save_json_report(report_path, metadata)
        report = new_output(
            execution,
            source,
            work,
            "media-metadata.json",
            "derived_visualization",
            "application/json",
            {"report_type": "ffprobe", **metadata},
        )
        outputs.append(
            finalize_derived_asset(
                report.id,
                report_path,
                [source.id],
                "extract_metadata",
                {"tool": "ffprobe", "schema_version": 2},
                execution.id,
            )
        )
        update_job(job.id, 90, {"metadata_asset_id": report.id, "duration_seconds": duration})

    if execution.pipeline_type == "reindex_only":
        return outputs

    if execution.pipeline_type == "standard_media_ingestion":
        clip_mode = str((execution.parameters or {}).get("processed_clip_mode", "preview_30s"))
        clip_spec = processed_clip_spec(clip_mode, source_duration)
        if clip_spec is not None:
            clip_filename, clip_seconds, clip_metadata = clip_spec
            with run_stage(
                execution.id,
                "processed_clip",
                {"asset_id": source.id, "processed_clip_mode": clip_mode},
            ) as job:
                clip_path = work / clip_filename
                create_processed_clip(source_path, clip_path, clip_seconds)
                clip = new_output(
                    execution,
                    source,
                    work,
                    clip_filename,
                    "processed_clip",
                    "video/mp4",
                    clip_metadata,
                )
                outputs.append(
                    finalize_derived_asset(
                        clip.id,
                        clip_path,
                        [source.id],
                        "transcode_clip",
                        {
                            **clip_metadata,
                            "codec": "h264",
                            "audio_codec": "aac_if_present",
                            "preset": "veryfast",
                            "faststart": True,
                        },
                        execution.id,
                    )
                )
                update_job(
                    job.id,
                    95,
                    {
                        "processed_clip_asset_id": clip.id,
                        "processed_clip_mode": clip_mode,
                    },
                )
        else:
            with SessionLocal() as db:
                current = db.get(PipelineExecution, execution.id)
                if current:
                    emit_event(
                        db,
                        current,
                        "stage.skipped",
                        {
                            "stage": "processed_clip",
                            "status": "skipped",
                            "reason": "processed_clip_mode=none",
                            "execution_progress": current.progress,
                        },
                    )
                    db.commit()

    parameters = execution.parameters or {}
    requested_frame_mode = str(
        parameters.get("frame_extraction_mode", settings.processing_default_frame_mode)
    )
    frame_interval = parameters.get("frame_interval_seconds")
    if execution.pipeline_type == "thumbnail_only":
        frame_mode = "representative"
        representative_count = 1
    else:
        frame_mode = requested_frame_mode
        representative_count = settings.processing_frame_count

    with SessionLocal() as db:
        quota = tenancy.ensure_quota(db, execution.tenant_id)
        usage = tenancy.ensure_usage(db, execution.tenant_id)
        maximum_frames = quota.max_frames_per_pipeline
        remaining_storage_bytes = max(0, quota.max_storage_bytes - usage.storage_bytes)
        db.commit()
    if duration > settings.processing_max_video_seconds and frame_mode in {
        "every_second",
        "custom_interval",
        "every_frame",
    }:
        FRAME_EXTRACTION_REJECTIONS.labels("duration_limit").inc()
        raise MediaProcessingError(
            f"Dense extraction is limited to {settings.processing_max_video_seconds:,} seconds "
            "per pipeline to protect shared worker capacity"
        )

    frame_dir = work / "frames"
    frame_rate = float((metadata.get("video") or {}).get("frame_rate") or 0)
    declared_frame_count = (metadata.get("video") or {}).get("declared_frame_count")
    frame_artifacts: list[FrameArtifact] = []
    frame_assets: list[Asset] = []
    with run_stage(
        execution.id,
        "frame_extraction",
        {
            "mode": frame_mode,
            "interval_seconds": frame_interval,
            "maximum_frames": maximum_frames,
        },
    ) as job:
        frame_artifacts, policy_summary = extract_frames_for_policy(
            source_path,
            frame_dir,
            mode=frame_mode,
            duration=duration,
            frame_rate=frame_rate,
            declared_frame_count=(
                int(declared_frame_count) if declared_frame_count is not None else None
            ),
            interval_seconds=(float(frame_interval) if frame_interval is not None else None),
            representative_count=representative_count,
            maximum_frames=maximum_frames,
            maximum_output_bytes=remaining_storage_bytes,
        )
        policy_summary = {
            **policy_summary,
            "duration_seconds": round(duration, 3),
            "source_frame_rate": frame_rate,
            "maximum_frames": maximum_frames,
            "quality": 2,
            "scale_max_width": 1280,
        }
        if frame_artifacts:
            frame_assets = finalize_frame_assets(
                execution,
                source,
                frame_artifacts,
                policy_summary,
                job.id,
            )
            outputs.extend(frame_assets)
            FRAME_ASSETS_CREATED.labels(frame_mode).inc(len(frame_assets))
        else:
            update_job(job.id, 95, {"frame_count": 0, "frame_policy": policy_summary})

    if not frame_artifacts:
        with SessionLocal() as db:
            current = db.get(PipelineExecution, execution.id)
            if current:
                for stage_name in ("derived_images", "visualization"):
                    emit_event(
                        db,
                        current,
                        "stage.skipped",
                        {
                            "stage": stage_name,
                            "status": "skipped",
                            "reason": "frame_extraction_mode=none",
                            "execution_progress": current.progress,
                        },
                    )
                db.commit()
        return outputs

    sampled_artifacts, sampled_assets = sample_frame_set(frame_artifacts, frame_assets)
    sample_paths = [artifact.path for artifact in sampled_artifacts]
    sample_timestamps = [artifact.timestamp_seconds for artifact in sampled_artifacts]
    middle_index = len(frame_artifacts) // 2
    middle_frame_path = frame_artifacts[middle_index].path
    middle_frame_asset = frame_assets[middle_index]

    with run_stage(execution.id, "derived_images", {"frame_asset_id": middle_frame_asset.id}) as job:
        generated = render_derived_images(
            middle_frame_path,
            sample_paths,
            sample_timestamps,
            work,
        )
        # filename, asset_type, media_type, path, sources, transform, parameters, input roles
        definitions: list[tuple[str, str, str, Path, list[str], str, dict[str, Any], list[str]]] = [
            (
                "center-crop.jpg",
                "crop",
                "image/jpeg",
                generated["crop"],
                [middle_frame_asset.id],
                "crop",
                {"box": list(generated["crop_box"]), "strategy": "center_72_percent"},
                ["source_frame"],
            ),
            (
                "thumbnail.webp",
                "thumbnail",
                "image/webp",
                generated["thumbnail"],
                [],
                "resize",
                {
                    "width": settings.processing_thumbnail_width,
                    "height": settings.processing_thumbnail_height,
                    "algorithm": "lanczos",
                },
                ["source_crop"],
            ),
        ]
        if execution.pipeline_type == "standard_media_ingestion":
            definitions.extend(
                [
                    (
                        "annotated-frame.jpg",
                        "annotated_image",
                        "image/jpeg",
                        generated["annotated"],
                        [middle_frame_asset.id],
                        "annotate",
                        {"annotation": "preview_crop_box", "box": list(generated["crop_box"])},
                        ["source_frame"],
                    ),
                    (
                        "contact-sheet.jpg",
                        "derived_visualization",
                        "image/jpeg",
                        generated["contact_sheet"],
                        [asset.id for asset in sampled_assets],
                        "compose_contact_sheet",
                        {
                            "columns": 2,
                            "sampled_frame_count": len(sampled_assets),
                            "total_frame_count": len(frame_assets),
                            "timestamps": sample_timestamps,
                        },
                        ["frame"] * len(sampled_assets),
                    ),
                ]
            )
        crop_asset: Asset | None = None
        for position, definition in enumerate(definitions, start=1):
            filename, asset_type, media_type, path, sources, transform, transform_parameters, roles = definition
            if transform == "resize":
                if crop_asset is None:
                    raise MediaProcessingError("Crop output missing before thumbnail generation")
                sources = [crop_asset.id]
            pending = new_output(
                execution,
                source,
                work,
                filename,
                asset_type,
                media_type,
                transform_parameters,
            )
            finalized = finalize_derived_asset(
                pending.id,
                path,
                sources,
                transform,
                transform_parameters,
                execution.id,
                roles,
            )
            if asset_type == "crop":
                crop_asset = finalized
            outputs.append(finalized)
            update_job(job.id, int(position / len(definitions) * 95), {asset_type: finalized.id})

    if execution.pipeline_type == "standard_media_ingestion":
        with run_stage(execution.id, "visualization", {"source_asset_id": source.id}) as job:
            timeline_path = work / "pipeline-timeline.png"
            render_timeline(
                timeline_path,
                duration,
                sample_timestamps,
                len(outputs) + 1,
            )
            timeline = new_output(
                execution,
                source,
                work,
                timeline_path.name,
                "derived_visualization",
                "image/png",
                {
                    "visualization_type": "media_timeline",
                    "timestamps": sample_timestamps,
                    "total_frame_count": len(frame_assets),
                },
            )
            outputs.append(
                finalize_derived_asset(
                    timeline.id,
                    timeline_path,
                    [source.id, *[asset.id for asset in sampled_assets]],
                    "render_timeline",
                    {
                        "timestamps": sample_timestamps,
                        "duration_seconds": duration,
                        "sampled_frame_count": len(sampled_assets),
                        "total_frame_count": len(frame_assets),
                    },
                    execution.id,
                    ["source_video", *(["frame"] * len(sampled_assets))],
                )
            )
            update_job(job.id, 95, {"visualization_asset_id": timeline.id})

    return outputs

def enforce_pixel_limit(width: int, height: int, limit: int, kind: str) -> None:
    """Refuse media whose decoded frame would be larger than the configured pixel budget."""
    if width * height > limit:
        raise MediaProcessingError(
            f"{kind} is {width}x{height} = {width * height:,} pixels; the limit is {limit:,} pixels"
        )


def process_image(execution: PipelineExecution, source: Asset, source_path: Path, work: Path) -> list[Asset]:
    outputs: list[Asset] = []
    with run_stage(execution.id, "metadata_extraction", {"asset_id": source.id}) as job:
        try:
            with Image.open(source_path) as header:  # reads the header only: no pixels decoded yet
                enforce_pixel_limit(header.width, header.height, settings.processing_max_image_pixels, "Image")
        except Image.DecompressionBombError as exc:  # Pillow's own guard fires at 2x its limit
            raise MediaProcessingError(f"Image refused as a decompression bomb: {exc}") from exc
        image = Image.open(source_path).convert("RGB")
        metadata = {"image": {"width": image.width, "height": image.height, "mode": image.mode}}
        with SessionLocal() as db:
            current_source = db.get(Asset, source.id)
            if current_source:
                current_source.metadata_json = {**(current_source.metadata_json or {}), **metadata}
                db.commit()
        update_job(job.id, 95, metadata)

    with run_stage(execution.id, "derived_images", {"asset_id": source.id}) as job:
        thumb_path = work / "thumbnail.webp"
        ImageOps.fit(
            Image.open(source_path).convert("RGB"),
            (settings.processing_thumbnail_width, settings.processing_thumbnail_height),
            method=Image.Resampling.LANCZOS,
        ).save(thumb_path, "WEBP", quality=84)
        thumbnail = new_output(
            execution,
            source,
            work,
            thumb_path.name,
            "thumbnail",
            "image/webp",
            {"width": settings.processing_thumbnail_width, "height": settings.processing_thumbnail_height},
        )
        outputs.append(
            finalize_derived_asset(
                thumbnail.id,
                thumb_path,
                [source.id],
                "resize",
                {
                    "width": settings.processing_thumbnail_width,
                    "height": settings.processing_thumbnail_height,
                    "algorithm": "lanczos",
                },
                execution.id,
            )
        )
        update_job(job.id, 95, {"thumbnail_asset_id": thumbnail.id})
    return outputs


def process_pipeline(execution_id: str) -> None:
    """Execute one pipeline exactly once at a time across all workers."""
    with execution_lock(execution_id) as acquired:
        if not acquired:
            return
        run_locked(execution_id)


def _bind_workload(execution_id: str) -> None:
    with SessionLocal() as db:
        execution = db.get(PipelineExecution, execution_id)
        if execution is not None:
            current_workload.set(Workload(tenant_id=execution.tenant_id, execution_id=execution.id))


def run_locked(execution_id: str) -> None:
    """Execute a claimed media pipeline and persist every state transition."""
    metrics_started = False
    terminal_status = JobStatus.FAILED.value
    pipeline_type = "unknown"
    _bind_workload(execution_id)
    try:
        with SessionLocal() as db:
            execution = db.get(PipelineExecution, execution_id)
            if execution is None or execution.status in {
                JobStatus.COMPLETED.value,
                JobStatus.CANCELLED.value,
            }:
                # Missing or terminal executions are safe no-ops. A durable
                # ``running`` state is intentionally resumable after worker loss.
                return
            if execution.status == JobStatus.FAILED.value:
                # User/API retry first moves a failed execution to ``retrying``.
                return
            pipeline_type = execution.pipeline_type
            PIPELINE_ACTIVE.inc()
            metrics_started = True
            source = db.get(Asset, execution.source_asset_id) if execution.source_asset_id else None
            if source is None or source.tenant_id != execution.tenant_id:
                raise MediaProcessingError("Source asset not found")
            resuming_after_worker_loss = execution.status == JobStatus.RUNNING.value
            execution.status = JobStatus.RUNNING.value
            execution.current_stage = "verification"
            execution.started_at = execution.started_at or utc_now()
            execution.completed_at = None
            execution.error_message = None
            emit_event(
                db,
                execution,
                "pipeline.resumed" if resuming_after_worker_loss else "pipeline.started",
                {
                    "status": "running",
                    "progress": execution.progress if resuming_after_worker_loss else 0,
                    "source_asset_id": source.id,
                    "pipeline_type": execution.pipeline_type,
                    "resumed_after_worker_loss": resuming_after_worker_loss,
                },
            )
            db.commit()
            source_id = source.id

        with tempfile.TemporaryDirectory(prefix=f"media-{execution_id[:8]}-") as temp_dir:
            work = Path(temp_dir)
            local_source_path = work / "source"
            source_path: str | Path = local_source_path

            with run_stage(execution_id, "verification", {"source_asset_id": source_id}) as job:
                with SessionLocal() as db:
                    execution = db.get(PipelineExecution, execution_id)
                    source = db.get(Asset, source_id)
                    if execution is None or source is None:
                        raise MediaProcessingError("Source disappeared during verification")
                    check_cancel(db, execution)
                version = source.object_version  # every read is pinned to the catalogued version
                metadata = storage.head(source.object_key, source.bucket, version)
                if source.size_bytes and metadata["size_bytes"] != source.size_bytes:
                    raise MediaProcessingError(
                        f"Size mismatch: expected {source.size_bytes}, found {metadata['size_bytes']}"
                    )

                stream_large_video = (
                    source.media_type.startswith("video/")
                    and metadata["size_bytes"] >= settings.processing_stream_source_threshold_bytes
                )
                needs_local_copy = (
                    pipeline_type in {"standard_media_ingestion", "thumbnail_only"}
                    and not stream_large_video
                    and source.media_type.startswith(("video/", "image/"))
                )
                checksum: str | None = None
                if needs_local_copy:
                    storage.download_file(source.object_key, local_source_path, source.bucket, version)
                    checksum = sha256_file(local_source_path)
                    verification_strategy = "download_and_sha256"
                elif source.checksum_verified_at is None or pipeline_type == "integrity_check":
                    # Never trusted: hash the stored bytes in one streamed pass, no local copy.
                    checksum, hashed = storage.sha256_object(source.object_key, source.bucket, version)
                    if hashed != metadata["size_bytes"]:
                        raise MediaProcessingError("Object changed while it was being verified")
                    verification_strategy = "stream_sha256"
                else:
                    verification_strategy = "previously_verified"
                if stream_large_video:
                    # FFmpeg reads the signed internal object URL and performs
                    # range requests. This avoids requiring a second 10 GB
                    # worker-local copy before processing begins.
                    source_path = storage.processing_url(source.object_key, source.bucket, version)

                declared = (source.checksum_sha256 or "").lower()
                if checksum and declared and checksum != declared:
                    # The bytes are not what the producer registered: never serve or derive from them.
                    update_source(source.id, lambda row: _mark_corrupt(row, declared, checksum))
                    raise PermanentProcessingError("Content SHA-256 does not match the checksum declared at upload")

                def record_verification(row: Asset) -> None:
                    row.size_bytes = metadata["size_bytes"]
                    row.etag = metadata.get("etag")
                    row.object_version = str(metadata.get("version_id") or "v1")
                    if checksum:
                        if row.integrity_status not in {"verified", "baselined"}:
                            row.integrity_status = "verified" if declared else "baselined"
                        row.checksum_sha256 = checksum
                        row.checksum_verified_at = utc_now()
                    if row.status == AssetStatus.VERIFYING.value and row.checksum_verified_at is not None:
                        row.status = AssetStatus.AVAILABLE.value  # verified: downloadable from now on
                    row.metadata_json = {**(row.metadata_json or {}), "verification_strategy": verification_strategy}

                update_source(source.id, record_verification)
                update_job(
                    job.id,
                    95,
                    {
                        "verified_size_bytes": metadata["size_bytes"],
                        "checksum_sha256": checksum,
                        "verification_strategy": verification_strategy,
                    },
                )

            with SessionLocal() as db:
                execution = db.get(PipelineExecution, execution_id)
                source = db.get(Asset, source_id)
                if execution is None or source is None:
                    raise MediaProcessingError("Source disappeared before processing")

            if pipeline_type in {"reindex_only", "integrity_check"}:
                outputs: list[Asset] = []
            elif source.media_type.startswith("video/"):
                outputs = process_video(execution, source, source_path, work)
            elif source.media_type.startswith("image/"):
                outputs = process_image(execution, source, Path(source_path), work)
            else:
                outputs = []

            with run_stage(execution_id, "search_indexing", {"asset_count": len(outputs) + 1}) as job:
                indexed_count = 0
                degraded_error: str | None = None
                try:
                    asset_ids = [source_id, *[asset.id for asset in outputs]]
                    batch_size = 500
                    with SessionLocal() as db:
                        for offset in range(0, len(asset_ids), batch_size):
                            batch_ids = asset_ids[offset : offset + batch_size]
                            assets = list(
                                db.scalars(
                                    select(Asset).where(Asset.id.in_(batch_ids))
                                )
                            )
                            get_search().bulk_index(assets, refresh=False)
                            indexed_count += len(assets)
                except Exception as exc:
                    # Search is a rebuildable projection. Keeping the pipeline
                    # successful preserves availability; API searches fall back
                    # to PostgreSQL and a reindex execution can repair the index.
                    degraded_error = str(exc)[:1000]
                update_job(
                    job.id,
                    95,
                    {
                        "indexed_assets": indexed_count,
                        "search_degraded": degraded_error is not None,
                        "search_error": degraded_error,
                    },
                )

            with run_stage(execution_id, "finalization", {"derived_asset_count": len(outputs)}) as job:
                with SessionLocal() as db:
                    execution = db.get(PipelineExecution, execution_id)
                    source = db.get(Asset, source_id)
                    if execution is None or source is None:
                        raise MediaProcessingError("Execution disappeared during finalization")
                    check_cancel(db, execution)
                    restore_source_status(source)
                    execution.status = JobStatus.COMPLETED.value
                    execution.current_stage = "completed"
                    execution.progress = 100
                    execution.completed_at = utc_now()
                    execution.result_summary = {
                        "source_asset_id": source.id,
                        "parameters": execution.parameters or {},
                        "derived_asset_ids": [asset.id for asset in outputs],
                        "derived_asset_count": len(outputs),
                        "asset_types": sorted({asset.asset_type for asset in outputs}),
                    }
                    emit_event(
                        db,
                        execution,
                        "pipeline.completed",
                        {
                            "status": "completed",
                            "progress": 100,
                            **execution.result_summary,
                        },
                        job.id,
                    )
                    outbox(db, execution.tenant_id, "pipeline_execution", execution.id, "pipeline.completed",
                           execution.result_summary)
                    tenant_id = execution.tenant_id
                    db.commit()
                invalidate_asset_cache(tenant_id, [source_id, *[asset.id for asset in outputs]])
                update_job(job.id, 99, {"status": "completed"})
            terminal_status = JobStatus.COMPLETED.value

    except ReservationLost:
        # Not a cancellation: the attempt lost its tenant slot and must not continue.
        # Leave the run resumable; the task layer re-queues it.
        terminal_status = JobStatus.RETRYING.value
        with SessionLocal() as db:
            execution = db.get(PipelineExecution, execution_id)
            if execution and execution.status not in {JobStatus.COMPLETED.value, JobStatus.CANCELLED.value}:
                execution.status = JobStatus.RETRYING.value
                emit_event(db, execution, "pipeline.reservation_lost",
                           {"status": "retrying", "progress": execution.progress})
                db.commit()
        raise
    except (PipelineCancelled, WorkloadAborted) as exc:
        terminal_status = JobStatus.CANCELLED.value
        with SessionLocal() as db:
            execution = db.get(PipelineExecution, execution_id)
            if execution:
                execution.status = JobStatus.CANCELLED.value
                execution.current_stage = "cancelled"
                execution.completed_at = utc_now()
                execution.error_message = str(exc)
                source = db.get(Asset, execution.source_asset_id) if execution.source_asset_id else None
                if source:
                    restore_source_status(source)
                emit_event(
                    db,
                    execution,
                    "pipeline.cancelled",
                    {"status": "cancelled", "progress": execution.progress},
                )
                db.commit()
        raise
    except Exception as exc:
        terminal_status = JobStatus.FAILED.value
        with SessionLocal() as db:
            execution = db.get(PipelineExecution, execution_id)
            if execution:
                execution.status = JobStatus.FAILED.value
                execution.current_stage = "failed"
                execution.completed_at = utc_now()
                execution.error_message = str(exc)[:2000]
                execution.error_class = classify(exc)
                source = db.get(Asset, execution.source_asset_id) if execution.source_asset_id else None
                if source:
                    # A derivative failure must not make verified original media unavailable,
                    # but it must never make unverified or corrupt bytes downloadable either.
                    restore_source_status(source)
                    source.metadata_json = {
                        **(source.metadata_json or {}),
                        "last_processing_error": str(exc)[:1000],
                        "last_failed_execution_id": execution.id,
                    }
                emit_event(
                    db,
                    execution,
                    "pipeline.failed",
                    {"status": "failed", "error": str(exc)[:1000], "progress": execution.progress},
                )
                db.commit()
        raise
    finally:
        if metrics_started:
            PIPELINE_ACTIVE.dec()
            PIPELINE_EXECUTIONS.labels(pipeline_type, terminal_status).inc()
