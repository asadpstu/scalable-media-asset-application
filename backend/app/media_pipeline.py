"""Real media processing workflow used by Celery workers.

The workflow intentionally uses standard command-line FFmpeg/FFprobe plus
Pillow. It is deterministic, container-friendly, and produces real derived
objects instead of simulated progress events.
"""
from __future__ import annotations

import hashlib
import json
import math
import shutil
import os
import socket
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

from PIL import Image, ImageDraw, ImageFont, ImageOps
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .cache import cache
from .config import get_settings
from .db import SessionLocal, engine
from .models import (
    Asset,
    AssetStatus,
    JobEvent,
    JobStatus,
    OutboxEvent,
    PipelineExecution,
    ProcessingJob,
    Transformation,
    TransformationInput,
    TransformationOutput,
    TenantQuota,
    utc_now,
)
from .observability import (
    FRAME_ASSETS_CREATED,
    FRAME_EXTRACTION_REJECTIONS,
    PIPELINE_ACTIVE,
    PIPELINE_EXECUTIONS,
    PIPELINE_STAGE_LATENCY,
)
from .search import search_service
from .storage import storage

settings = get_settings()



_SQLITE_EXECUTION_LOCKS: dict[str, threading.Lock] = {}
_SQLITE_EXECUTION_LOCKS_GUARD = threading.Lock()


def _advisory_lock_key(execution_id: str) -> int:
    """Create a stable signed 64-bit PostgreSQL advisory-lock key."""
    raw = hashlib.sha256(f"media-pipeline:{execution_id}".encode("utf-8")).digest()[:8]
    return int.from_bytes(raw, byteorder="big", signed=True)


@contextmanager
def _execution_lock(execution_id: str) -> Iterator[bool]:
    """Hold one execution lock for the complete media-processing attempt.

    PostgreSQL session advisory locks are automatically released when a worker
    process dies and its database connection closes. That allows Celery's late
    acknowledgement redelivery to safely resume a pipeline whose durable state
    is still ``running``. Concurrent duplicate deliveries simply return.
    """
    if engine.dialect.name == "postgresql":
        connection = engine.connect()
        acquired = False
        key = _advisory_lock_key(execution_id)
        try:
            acquired = bool(
                connection.exec_driver_sql(
                    "SELECT pg_try_advisory_lock(%s)",
                    (key,),
                ).scalar()
            )
            yield acquired
        finally:
            if acquired:
                try:
                    connection.exec_driver_sql(
                        "SELECT pg_advisory_unlock(%s)",
                        (key,),
                    )
                except Exception:
                    # Closing the session releases the advisory lock even when
                    # the explicit unlock cannot be executed.
                    pass
            connection.close()
        return

    # SQLite is used only for portable unit/schema tests. An in-process lock
    # provides equivalent duplicate suppression for those tests.
    with _SQLITE_EXECUTION_LOCKS_GUARD:
        lock = _SQLITE_EXECUTION_LOCKS.setdefault(execution_id, threading.Lock())
    acquired = lock.acquire(blocking=False)
    try:
        yield acquired
    finally:
        if acquired:
            lock.release()

STAGE_PROGRESS = {
    "verification": 8,
    "metadata_extraction": 18,
    "processed_clip": 32,
    "frame_extraction": 55,
    "derived_images": 78,
    "visualization": 88,
    "search_indexing": 96,
    "finalization": 100,
}


class PipelineCancelled(RuntimeError):
    """Raised when a user cancellation is observed at a safe checkpoint."""


class MediaProcessingError(RuntimeError):
    """Raised when a media command produces an unusable output."""


def _invalidate_asset_cache(tenant_id: str, asset_ids: list[str]) -> None:
    """Invalidate metadata, preview, and delivery decisions after durable changes."""
    keys: list[str] = []
    for asset_id in dict.fromkeys(asset_ids):
        keys.extend(
            [
                f"asset:{tenant_id}:{asset_id}",
                f"preview:{tenant_id}:{asset_id}",
                f"download:{tenant_id}:{asset_id}",
            ]
        )
    cache.delete(*keys)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _run(command: list[str], timeout: int = 180) -> subprocess.CompletedProcess[str]:
    """Run a media command without shell interpolation and capture diagnostics."""
    result = subprocess.run(
        command,
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )
    if result.returncode != 0:
        message = result.stderr.strip()[-2000:] or result.stdout.strip()[-2000:]
        raise MediaProcessingError(f"Command failed ({command[0]}): {message}")
    return result


def _probe(path: str | Path) -> dict[str, Any]:
    result = _run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_format",
            "-show_streams",
            "-of",
            "json",
            str(path),
        ],
        timeout=60,
    )
    payload = json.loads(result.stdout)
    video_stream = next(
        (stream for stream in payload.get("streams", []) if stream.get("codec_type") == "video"),
        {},
    )
    format_info = payload.get("format", {})
    duration = float(format_info.get("duration") or video_stream.get("duration") or 0)
    frame_rate_raw = (
        video_stream.get("avg_frame_rate")
        or video_stream.get("r_frame_rate")
        or "0/1"
    )
    try:
        numerator, denominator = frame_rate_raw.split("/", 1)
        frame_rate = float(numerator) / max(float(denominator), 1.0)
    except (ValueError, ZeroDivisionError):
        frame_rate = 0.0
    declared_frames_raw = video_stream.get("nb_frames")
    try:
        declared_frame_count = int(declared_frames_raw) if declared_frames_raw not in {None, "N/A"} else 0
    except (TypeError, ValueError):
        declared_frame_count = 0
    if frame_rate <= 0 and declared_frame_count > 0 and duration > 0:
        frame_rate = declared_frame_count / duration
    return {
        "format_name": format_info.get("format_name"),
        "duration_seconds": round(duration, 3),
        "bit_rate": int(format_info.get("bit_rate") or 0),
        "video": {
            "codec": video_stream.get("codec_name"),
            "width": int(video_stream.get("width") or 0),
            "height": int(video_stream.get("height") or 0),
            "frame_rate": round(frame_rate, 3),
            "declared_frame_count": declared_frame_count or None,
            "pixel_format": video_stream.get("pix_fmt"),
        },
        "streams": [
            {
                "index": stream.get("index"),
                "type": stream.get("codec_type"),
                "codec": stream.get("codec_name"),
            }
            for stream in payload.get("streams", [])
        ],
    }


def _emit(
    db: Session,
    execution: PipelineExecution,
    event_type: str,
    payload: dict[str, Any],
    job_id: str | None = None,
) -> None:
    db.add(
        JobEvent(
            tenant_id=execution.tenant_id,
            execution_id=execution.id,
            job_id=job_id,
            event_type=event_type,
            payload=payload,
        )
    )


def _check_cancel(db: Session, execution: PipelineExecution) -> None:
    db.refresh(execution)
    if execution.cancel_requested:
        raise PipelineCancelled("Pipeline cancellation requested")


@contextmanager
def _stage(
    execution_id: str,
    stage: str,
    input_summary: dict[str, Any] | None = None,
) -> Iterator[ProcessingJob]:
    """Persist a processing-stage lifecycle and Prometheus duration metric."""
    started = time.perf_counter()
    with SessionLocal() as db:
        execution = db.get(PipelineExecution, execution_id)
        if execution is None:
            raise MediaProcessingError("Pipeline execution no longer exists")
        _check_cancel(db, execution)
        prior_attempts = int(
            db.scalar(
                select(func.count())
                .select_from(ProcessingJob)
                .where(
                    ProcessingJob.execution_id == execution_id,
                    ProcessingJob.stage == stage,
                )
            )
            or 0
        )
        job = ProcessingJob(
            tenant_id=execution.tenant_id,
            execution_id=execution.id,
            stage=stage,
            status=JobStatus.RUNNING.value,
            progress=1,
            retry_count=prior_attempts,
            input_summary=input_summary or {},
            worker_name=socket.gethostname(),
            started_at=utc_now(),
        )
        execution.current_stage = stage
        execution.status = JobStatus.RUNNING.value
        execution.started_at = execution.started_at or utc_now()
        db.add(job)
        db.flush()
        _emit(
            db,
            execution,
            "stage.started",
            {
                "stage": stage,
                "status": "running",
                "progress": 1,
                "execution_progress": execution.progress,
            },
            job.id,
        )
        db.commit()
        db.refresh(job)

    try:
        yield job
    except Exception as exc:
        with SessionLocal() as db:
            execution = db.get(PipelineExecution, execution_id)
            current = db.get(ProcessingJob, job.id)
            if execution and current:
                current.status = (
                    JobStatus.CANCELLED.value
                    if isinstance(exc, PipelineCancelled)
                    else JobStatus.FAILED.value
                )
                current.error_message = str(exc)[:2000]
                current.completed_at = utc_now()
                current.metrics = {"duration_seconds": round(time.perf_counter() - started, 3)}
                _emit(
                    db,
                    execution,
                    "stage.failed" if not isinstance(exc, PipelineCancelled) else "stage.cancelled",
                    {
                        "stage": stage,
                        "status": current.status,
                        "error": current.error_message,
                        "execution_progress": execution.progress,
                    },
                    current.id,
                )
                db.commit()
        PIPELINE_STAGE_LATENCY.labels(stage, "cancelled" if isinstance(exc, PipelineCancelled) else "failed").observe(
            time.perf_counter() - started
        )
        raise
    else:
        with SessionLocal() as db:
            execution = db.get(PipelineExecution, execution_id)
            current = db.get(ProcessingJob, job.id)
            if execution and current:
                current.status = JobStatus.COMPLETED.value
                current.progress = 100
                current.completed_at = utc_now()
                current.metrics = {
                    **(current.metrics or {}),
                    "duration_seconds": round(time.perf_counter() - started, 3),
                }
                execution.progress = STAGE_PROGRESS.get(stage, execution.progress)
                _emit(
                    db,
                    execution,
                    "stage.completed",
                    {
                        "stage": stage,
                        "status": "completed",
                        "progress": 100,
                        "execution_progress": execution.progress,
                        "outputs": current.output_summary,
                    },
                    current.id,
                )
                db.commit()
        PIPELINE_STAGE_LATENCY.labels(stage, "completed").observe(
            time.perf_counter() - started
        )


def _update_job(job_id: str, progress: int, output: dict[str, Any] | None = None) -> None:
    with SessionLocal() as db:
        job = db.get(ProcessingJob, job_id)
        if job is None:
            return
        job.progress = max(1, min(progress, 99))
        if output:
            job.output_summary = {**(job.output_summary or {}), **output}
        execution = db.get(PipelineExecution, job.execution_id)
        if execution:
            _emit(
                db,
                execution,
                "stage.progress",
                {
                    "stage": job.stage,
                    "status": job.status,
                    "progress": job.progress,
                    "execution_progress": execution.progress,
                    "outputs": job.output_summary,
                },
                job.id,
            )
        db.commit()


def _create_pending_asset(
    tenant_id: str,
    asset_type: str,
    media_type: str,
    filename: str,
    object_key: str,
    metadata: dict[str, Any],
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
                Asset.object_key == object_key,
                Asset.object_version == "v1",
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


def _finalize_derived_asset(
    asset_id: str,
    path: Path,
    source_asset_ids: list[str],
    transformation_type: str,
    parameters: dict[str, Any],
    execution_id: str,
    input_roles: list[str] | None = None,
) -> Asset:
    """Upload a derived object, then atomically finalize metadata and lineage."""
    with SessionLocal() as db:
        asset = db.get(Asset, asset_id)
        execution = db.get(PipelineExecution, execution_id)
        if asset is None or execution is None:
            raise MediaProcessingError("Derived asset or execution disappeared")
        object_key = asset.object_key
        media_type = asset.media_type

    try:
        provider = storage.upload_file(
            path,
            object_key,
            media_type,
            metadata={"source-execution-id": execution_id},
            cache_control=settings.immutable_cache_control,
        )
    except Exception:
        with SessionLocal() as db:
            asset = db.get(Asset, asset_id)
            if asset:
                asset.status = AssetStatus.FAILED.value
                db.commit()
        raise

    checksum = _sha256(path)
    with SessionLocal() as db:
        asset = db.get(Asset, asset_id)
        execution = db.get(PipelineExecution, execution_id)
        if asset is None or execution is None:
            raise MediaProcessingError("Derived asset or execution disappeared")
        asset.size_bytes = path.stat().st_size
        asset.checksum_sha256 = checksum
        asset.etag = provider.get("etag")
        asset.object_version = str(provider.get("version_id") or "v1")
        asset.status = AssetStatus.AVAILABLE.value

        transformation = db.scalar(
            select(Transformation)
            .join(
                TransformationOutput,
                TransformationOutput.transformation_id == Transformation.id,
            )
            .where(
                Transformation.execution_id == execution_id,
                Transformation.transformation_type == transformation_type,
                TransformationOutput.asset_id == asset.id,
            )
        )
        if transformation is None:
            transformation = Transformation(
                tenant_id=asset.tenant_id,
                transformation_type=transformation_type,
                transformation_version="1.0.0",
                parameters=parameters,
                code_version=settings.code_version,
                container_image=settings.container_image,
                execution_id=execution_id,
            )
            db.add(transformation)
            db.flush()
            roles = input_roles or ["source"] * len(source_asset_ids)
            for ordinal, source_id in enumerate(source_asset_ids):
                db.add(
                    TransformationInput(
                        transformation_id=transformation.id,
                        asset_id=source_id,
                        input_role=roles[ordinal],
                        ordinal=ordinal,
                    )
                )
            db.add(
                TransformationOutput(
                    transformation_id=transformation.id,
                    asset_id=asset.id,
                    output_role="derived",
                    ordinal=0,
                )
            )
        else:
            transformation.parameters = parameters
            transformation.code_version = settings.code_version
            transformation.container_image = settings.container_image
        db.add(
            OutboxEvent(
                tenant_id=asset.tenant_id,
                aggregate_type="asset",
                aggregate_id=asset.id,
                event_type="asset.available",
                payload={"asset_id": asset.id, "transformation_id": transformation.id},
            )
        )
        tenant_id = asset.tenant_id
        db.commit()
        db.refresh(asset)
    _invalidate_asset_cache(tenant_id, [asset.id, *source_asset_ids])
    try:
        search_service.index_asset(asset, refresh=False)
    except Exception:
        # PostgreSQL remains authoritative. The final indexing stage and outbox
        # allow the projection to be rebuilt without losing the media result.
        pass
    return asset


def _new_output(
    execution: PipelineExecution,
    source: Asset,
    work: Path,
    filename: str,
    asset_type: str,
    media_type: str,
    metadata: dict[str, Any],
) -> Asset:
    key = f"{execution.tenant_id}/derived/{source.id}/{execution.id}/{filename}"
    return _create_pending_asset(
        execution.tenant_id,
        asset_type,
        media_type,
        filename,
        key,
        {**metadata, "source_asset_id": source.id, "pipeline_execution_id": execution.id},
    )


def _save_json_report(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


def _extract_frame(source: str | Path, destination: Path, timestamp: float) -> None:
    _run(
        [
            "ffmpeg",
            "-y",
            "-ss",
            f"{timestamp:.3f}",
            "-i",
            str(source),
            "-frames:v",
            "1",
            "-vf",
            "scale='min(1280,iw)':-2",
            "-q:v",
            "2",
            str(destination),
        ]
    )
    if not destination.exists() or destination.stat().st_size == 0:
        raise MediaProcessingError(f"FFmpeg did not create {destination.name}")


def _create_processed_clip(
    source: str | Path,
    destination: Path,
    seconds: float | None,
) -> None:
    """Create a browser-optimized H.264 derivative.

    ``seconds`` limits preview modes. ``None`` intentionally transcodes the
    complete source for the explicit full-duration option. Optional audio is
    retained when present, and MP4 metadata is moved to the front for fast
    browser start and efficient range requests.
    """
    command = [
        "ffmpeg",
        "-y",
        "-i",
        str(source),
    ]
    if seconds is not None:
        command.extend(["-t", f"{seconds:.3f}"])
    command.extend(
        [
            "-map",
            "0:v:0",
            "-map",
            "0:a?",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-tune",
            "fastdecode",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-movflags",
            "+faststart",
            str(destination),
        ]
    )
    timeout = (
        settings.processing_full_clip_timeout_seconds
        if seconds is None
        else max(240, int(seconds * 20))
    )
    _run(command, timeout=timeout)


def _processed_clip_spec(
    mode: str,
    source_duration: float,
) -> tuple[str, float | None, dict[str, Any]] | None:
    """Resolve a persisted clip mode into filename and FFmpeg duration.

    The return value is ``None`` for the explicit no-clip option. Preview
    durations are capped by the known source duration; full mode omits the
    FFmpeg ``-t`` argument so the complete source is transcoded.
    """
    normalized = mode if mode in {"preview_3s", "preview_30s", "full", "none"} else "preview_30s"
    if normalized == "none":
        return None
    if normalized == "full":
        return (
            "processed-full.mp4",
            None,
            {
                "clip_mode": normalized,
                "requested_duration_seconds": "full",
                "duration_seconds": round(source_duration, 3),
                "purpose": "full_duration_optimized_copy",
            },
        )
    requested = 3.0 if normalized == "preview_3s" else 30.0
    effective = min(requested, source_duration) if source_duration > 0 else requested
    return (
        f"processed-preview-{int(requested)}s.mp4",
        effective,
        {
            "clip_mode": normalized,
            "requested_duration_seconds": int(requested),
            "duration_seconds": round(effective, 3),
            "purpose": "browser_preview",
        },
    )



@dataclass(frozen=True)
class FrameArtifact:
    """One extracted frame and its lineage metadata."""

    path: Path
    frame_index: int
    timestamp_seconds: float
    timestamp_is_estimated: bool = False


def _frame_count_estimate(
    mode: str,
    duration: float,
    frame_rate: float,
    interval_seconds: float | None,
    representative_count: int,
    declared_frame_count: int | None = None,
) -> int:
    """Estimate output cardinality before a potentially expensive FFmpeg run."""
    if mode == "none":
        return 0
    if mode == "representative":
        return max(1, representative_count)
    if duration <= 0:
        return 1
    if mode == "every_second":
        return max(1, math.ceil(duration))
    if mode == "custom_interval":
        interval = float(interval_seconds or 0)
        if interval <= 0:
            raise MediaProcessingError("A positive custom frame interval is required")
        return max(1, math.ceil(duration / interval))
    if mode == "every_frame":
        if declared_frame_count and declared_frame_count > 0:
            return declared_frame_count
        if frame_rate <= 0:
            raise MediaProcessingError(
                "The source frame rate could not be determined for every-frame extraction"
            )
        return max(1, math.ceil(duration * frame_rate))
    raise MediaProcessingError(f"Unsupported frame extraction mode: {mode}")


def _representative_timestamps(duration: float, count: int) -> list[float]:
    if duration > 0.1:
        return [
            max(0.0, min(duration - 0.05, duration * (index + 1) / (count + 1)))
            for index in range(count)
        ]
    return [0.0 for _ in range(count)]


def _extract_frames_for_policy(
    source: str | Path,
    output_dir: Path,
    *,
    mode: str,
    duration: float,
    frame_rate: float,
    declared_frame_count: int | None,
    interval_seconds: float | None,
    representative_count: int,
    maximum_frames: int,
    maximum_output_bytes: int | None = None,
) -> tuple[list[FrameArtifact], dict[str, Any]]:
    """Extract frames with one FFmpeg process for dense policies.

    Representative sampling uses input seeking for a small fixed set. Interval
    and every-frame modes use one sequential decode, avoiding one FFmpeg process
    per output frame. ``maximum_frames + 1`` is requested as a hard guard so a
    wrong estimate cannot create an unbounded derivative explosion.
    """
    normalized = mode if mode in {
        "representative", "every_second", "custom_interval", "every_frame", "none"
    } else "representative"
    estimate = _frame_count_estimate(
        normalized,
        duration,
        frame_rate,
        interval_seconds,
        representative_count,
        declared_frame_count,
    )
    if estimate > maximum_frames:
        FRAME_EXTRACTION_REJECTIONS.labels("frame_limit").inc()
        raise MediaProcessingError(
            f"Frame policy would create approximately {estimate:,} frames, exceeding "
            f"the tenant limit of {maximum_frames:,}. Increase the interval or quota."
        )
    if normalized == "none":
        return [], {
            "mode": normalized,
            "estimated_frame_count": 0,
            "actual_frame_count": 0,
            "strategy": "skipped",
        }

    output_dir.mkdir(parents=True, exist_ok=True)
    estimated_output_bytes: int | None = None
    if normalized in {"every_second", "custom_interval", "every_frame"}:
        estimate_path = output_dir.parent / ".frame-size-estimate.jpg"
        try:
            _extract_frame(source, estimate_path, max(0.0, duration / 2))
            sample_bytes = max(1, estimate_path.stat().st_size)
        finally:
            estimate_path.unlink(missing_ok=True)
        estimated_output_bytes = math.ceil(
            sample_bytes * estimate * settings.processing_frame_size_safety_factor
        )
        free_bytes = shutil.disk_usage(output_dir.parent).free
        usable_bytes = max(0, free_bytes - settings.processing_min_free_disk_bytes)
        if estimated_output_bytes > usable_bytes:
            FRAME_EXTRACTION_REJECTIONS.labels("worker_disk").inc()
            raise MediaProcessingError(
                f"Estimated frame output requires {estimated_output_bytes:,} bytes, but the "
                f"worker has only {usable_bytes:,} bytes available after its safety reserve"
            )
        if maximum_output_bytes is not None and estimated_output_bytes > maximum_output_bytes:
            FRAME_EXTRACTION_REJECTIONS.labels("storage_quota").inc()
            raise MediaProcessingError(
                f"Estimated frame output requires {estimated_output_bytes:,} bytes, exceeding "
                f"the remaining workspace storage budget of {maximum_output_bytes:,} bytes"
            )

    if normalized == "representative":
        timestamps = _representative_timestamps(duration, representative_count)
        artifacts: list[FrameArtifact] = []
        for index, timestamp in enumerate(timestamps, start=1):
            path = output_dir / f"frame-{index:08d}.jpg"
            _extract_frame(source, path, timestamp)
            artifacts.append(FrameArtifact(path, index, round(timestamp, 6), False))
        return artifacts, {
            "mode": normalized,
            "estimated_frame_count": estimate,
            "actual_frame_count": len(artifacts),
            "strategy": "seeked_representative_samples",
            "representative_count": representative_count,
            "estimated_output_bytes": None,
        }

    pattern = output_dir / "frame-%08d.jpg"
    filters: list[str] = []
    effective_interval: float | None = None
    if normalized == "every_second":
        effective_interval = 1.0
        filters.append("fps=1")
    elif normalized == "custom_interval":
        effective_interval = float(interval_seconds or 1.0)
        filters.append(f"fps=1/{effective_interval:.9f}")
    filters.append("scale='min(1280,iw)':-2")

    command = ["ffmpeg", "-y", "-i", str(source)]
    if normalized == "every_frame":
        command.extend(["-vsync", "0"])
    command.extend(
        [
            "-vf",
            ",".join(filters),
            "-q:v",
            "2",
            "-frames:v",
            str(maximum_frames + 1),
            str(pattern),
        ]
    )
    timeout = min(
        settings.processing_frame_extraction_timeout_seconds,
        max(300, int(max(duration, 1.0) * (12 if normalized == "every_frame" else 6))),
    )
    _run(command, timeout=timeout)
    paths = sorted(output_dir.glob("frame-*.jpg"))
    if len(paths) > maximum_frames:
        raise MediaProcessingError(
            f"Extraction produced more than the tenant limit of {maximum_frames:,} frames"
        )
    if not paths:
        raise MediaProcessingError("FFmpeg did not produce any frames")

    artifacts = []
    for index, path in enumerate(paths, start=1):
        if effective_interval is not None:
            timestamp = min(max(duration, 0.0), (index - 1) * effective_interval)
            estimated_timestamp = False
        else:
            effective_fps = frame_rate if frame_rate > 0 else (
                len(paths) / duration if duration > 0 else 1.0
            )
            timestamp = (index - 1) / max(effective_fps, 0.001)
            estimated_timestamp = True
        artifacts.append(
            FrameArtifact(path, index, round(timestamp, 6), estimated_timestamp)
        )
    return artifacts, {
        "mode": normalized,
        "interval_seconds": effective_interval,
        "estimated_frame_count": estimate,
        "actual_frame_count": len(artifacts),
        "strategy": "single_pass_ffmpeg_sequence",
        "timestamps_estimated": normalized == "every_frame",
        "estimated_output_bytes": estimated_output_bytes,
    }


def _prepare_frame_assets(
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


def _finalize_frame_assets(
    execution: PipelineExecution,
    source: Asset,
    artifacts: list[FrameArtifact],
    policy_summary: dict[str, Any],
    job_id: str,
) -> list[Asset]:
    """Upload and register frame assets in bounded, retry-safe batches.

    One transformation represents the extraction operation and has many output
    edges. This keeps lineage semantically correct and avoids one transformation
    row per frame. Each committed batch is durable; retries reuse deterministic
    rows and object keys.
    """
    prepared = _prepare_frame_assets(execution, source, artifacts)
    batch_size = max(1, settings.processing_frame_batch_size)
    finalized: list[Asset] = []
    for offset in range(0, len(prepared), batch_size):
        batch = prepared[offset : offset + batch_size]
        uploaded: dict[str, dict[str, Any]] = {}

        def upload_one(item: tuple[FrameArtifact, str, str]) -> tuple[str, dict[str, Any]]:
            artifact, asset_id, object_key = item
            provider = storage.upload_file(
                artifact.path,
                object_key,
                "image/jpeg",
                metadata={
                    "source-execution-id": execution.id,
                    "frame-index": str(artifact.frame_index),
                },
                cache_control=settings.immutable_cache_control,
            )
            return asset_id, {
                "provider": provider,
                "size_bytes": artifact.path.stat().st_size,
                "checksum": _sha256(artifact.path),
                "artifact": artifact,
                "object_key": object_key,
            }

        try:
            with ThreadPoolExecutor(
                max_workers=max(1, settings.processing_frame_upload_concurrency)
            ) as pool:
                futures = [pool.submit(upload_one, item) for item in batch]
                for future in as_completed(futures):
                    asset_id, result = future.result()
                    uploaded[asset_id] = result
        except Exception:
            for result in uploaded.values():
                try:
                    storage.delete_object(result["object_key"])
                except Exception:
                    pass
            with SessionLocal() as db:
                for _, asset_id, _ in batch:
                    asset = db.get(Asset, asset_id)
                    if asset:
                        asset.status = AssetStatus.FAILED.value
                db.commit()
            raise

        with SessionLocal() as db:
            quota = db.get(TenantQuota, execution.tenant_id)
            batch_ids = [asset_id for _, asset_id, _ in batch]
            used_without_batch = int(
                db.scalar(
                    select(func.coalesce(func.sum(Asset.size_bytes), 0)).where(
                        Asset.tenant_id == execution.tenant_id,
                        Asset.status != AssetStatus.DELETED.value,
                        Asset.id.notin_(batch_ids),
                    )
                )
                or 0
            )
            batch_bytes = sum(int(item["size_bytes"]) for item in uploaded.values())
            if quota and used_without_batch + batch_bytes > quota.max_storage_bytes:
                for result in uploaded.values():
                    try:
                        storage.delete_object(result["object_key"])
                    except Exception:
                        pass
                for _, asset_id, _ in batch:
                    asset = db.get(Asset, asset_id)
                    if asset:
                        asset.status = AssetStatus.FAILED.value
                db.commit()
                raise MediaProcessingError("Derived frames would exceed the tenant storage quota")

            transformation = db.scalar(
                select(Transformation).where(
                    Transformation.execution_id == execution.id,
                    Transformation.transformation_type == "extract_frames",
                )
            )
            if transformation is None:
                transformation = Transformation(
                    tenant_id=execution.tenant_id,
                    transformation_type="extract_frames",
                    transformation_version="2.0.0",
                    parameters=policy_summary,
                    code_version=settings.code_version,
                    container_image=settings.container_image,
                    execution_id=execution.id,
                )
                db.add(transformation)
                db.flush()
                db.add(
                    TransformationInput(
                        transformation_id=transformation.id,
                        asset_id=source.id,
                        input_role="source_video",
                        ordinal=0,
                    )
                )
            else:
                transformation.parameters = policy_summary
                transformation.code_version = settings.code_version
                transformation.container_image = settings.container_image

            existing_output_ids = set(
                db.scalars(
                    select(TransformationOutput.asset_id).where(
                        TransformationOutput.transformation_id == transformation.id,
                        TransformationOutput.asset_id.in_([asset_id for _, asset_id, _ in batch]),
                    )
                )
            )
            batch_assets: list[Asset] = []
            for artifact, asset_id, _ in batch:
                result = uploaded[asset_id]
                asset = db.get(Asset, asset_id)
                if asset is None:
                    raise MediaProcessingError("Prepared frame asset disappeared")
                provider = result["provider"]
                asset.size_bytes = int(result["size_bytes"])
                asset.checksum_sha256 = str(result["checksum"])
                asset.etag = provider.get("etag")
                asset.object_version = str(provider.get("version_id") or "v1")
                asset.status = AssetStatus.AVAILABLE.value
                if asset_id not in existing_output_ids:
                    db.add(
                        TransformationOutput(
                            transformation_id=transformation.id,
                            asset_id=asset.id,
                            output_role="frame",
                            ordinal=artifact.frame_index - 1,
                        )
                    )
                db.add(
                    OutboxEvent(
                        tenant_id=asset.tenant_id,
                        aggregate_type="asset",
                        aggregate_id=asset.id,
                        event_type="asset.available",
                        payload={
                            "asset_id": asset.id,
                            "transformation_id": transformation.id,
                        },
                    )
                )
                batch_assets.append(asset)
            db.commit()
            for asset in batch_assets:
                db.refresh(asset)
            finalized.extend(batch_assets)

        _invalidate_asset_cache(
            execution.tenant_id,
            [source.id, *[asset.id for asset in finalized[-len(batch) :]]],
        )
        _update_job(
            job_id,
            min(95, int(len(finalized) / max(len(prepared), 1) * 95)),
            {
                "frame_count": len(finalized),
                "frame_asset_ids_preview": [asset.id for asset in finalized[-10:]],
                "frame_policy": policy_summary,
            },
        )
    return finalized


def _sample_frame_set(
    artifacts: list[FrameArtifact],
    assets: list[Asset],
    limit: int = 12,
) -> tuple[list[FrameArtifact], list[Asset]]:
    """Choose a bounded representative set for contact sheets and timelines."""
    if len(artifacts) <= limit:
        return artifacts, assets
    indexes = sorted(
        {
            round(position * (len(artifacts) - 1) / (limit - 1))
            for position in range(limit)
        }
    )
    return [artifacts[index] for index in indexes], [assets[index] for index in indexes]

def _font(size: int = 24) -> ImageFont.ImageFont:
    for path in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf",
    ):
        if Path(path).exists():
            return ImageFont.truetype(path, size=size)
    return ImageFont.load_default()


def _derived_images(
    middle_frame: Path,
    frame_paths: list[Path],
    timestamps: list[float],
    work: Path,
) -> dict[str, Any]:
    image = Image.open(middle_frame).convert("RGB")
    width, height = image.size
    crop_width = max(1, int(width * 0.72))
    crop_height = max(1, int(height * 0.72))
    left = max(0, (width - crop_width) // 2)
    top = max(0, (height - crop_height) // 2)
    box = (left, top, left + crop_width, top + crop_height)

    crop_path = work / "center-crop.jpg"
    crop = image.crop(box)
    crop.save(crop_path, quality=92)

    thumbnail_path = work / "thumbnail.webp"
    thumb = ImageOps.fit(
        crop,
        (settings.processing_thumbnail_width, settings.processing_thumbnail_height),
        method=Image.Resampling.LANCZOS,
    )
    thumb.save(thumbnail_path, "WEBP", quality=84, method=6)

    annotated_path = work / "annotated-frame.jpg"
    annotated = image.copy()
    draw = ImageDraw.Draw(annotated)
    line_width = max(3, width // 240)
    draw.rectangle(box, outline=(255, 76, 76), width=line_width)
    label = "Auto preview crop"
    font = _font(max(16, width // 48))
    text_box = draw.textbbox((0, 0), label, font=font)
    label_height = text_box[3] - text_box[1] + 14
    draw.rectangle((left, max(0, top - label_height), left + text_box[2] + 20, top), fill=(12, 18, 32))
    draw.text((left + 10, max(2, top - label_height + 7)), label, fill=(255, 255, 255), font=font)
    annotated.save(annotated_path, quality=90)

    sheet_path = work / "contact-sheet.jpg"
    thumbs: list[Image.Image] = []
    cell_w, cell_h = 420, 250
    for frame_path, timestamp in zip(frame_paths, timestamps, strict=True):
        frame = Image.open(frame_path).convert("RGB")
        frame = ImageOps.fit(frame, (cell_w, cell_h - 36), method=Image.Resampling.LANCZOS)
        canvas = Image.new("RGB", (cell_w, cell_h), (15, 23, 42))
        canvas.paste(frame, (0, 0))
        ImageDraw.Draw(canvas).text(
            (12, cell_h - 29),
            f"t = {timestamp:.2f}s",
            fill=(230, 238, 250),
            font=_font(18),
        )
        thumbs.append(canvas)
    columns = 2
    rows = math.ceil(len(thumbs) / columns)
    sheet = Image.new("RGB", (columns * cell_w, rows * cell_h), (8, 13, 24))
    for index, thumb_item in enumerate(thumbs):
        sheet.paste(thumb_item, ((index % columns) * cell_w, (index // columns) * cell_h))
    sheet.save(sheet_path, quality=88)

    return {
        "crop": crop_path,
        "thumbnail": thumbnail_path,
        "annotated": annotated_path,
        "contact_sheet": sheet_path,
        "crop_box": box,
    }


def _timeline_visualization(
    destination: Path,
    duration: float,
    timestamps: list[float],
    derived_count: int,
) -> None:
    width, height = 1200, 300
    image = Image.new("RGB", (width, height), (8, 13, 24))
    draw = ImageDraw.Draw(image)
    title_font = _font(30)
    body_font = _font(20)
    draw.text((48, 30), "Media derivation timeline", fill=(244, 247, 255), font=title_font)
    draw.text(
        (48, 78),
        f"{duration:.2f}s source · {derived_count} derived assets",
        fill=(155, 170, 200),
        font=body_font,
    )
    line_y = 190
    left, right = 70, width - 70
    draw.line((left, line_y, right, line_y), fill=(79, 112, 255), width=8)
    effective_duration = max(duration, 1.0)
    for index, timestamp in enumerate(timestamps, start=1):
        x = int(left + (timestamp / effective_duration) * (right - left))
        draw.ellipse((x - 12, line_y - 12, x + 12, line_y + 12), fill=(93, 223, 179))
        draw.text((x - 35, line_y + 28), f"F{index}", fill=(226, 235, 250), font=body_font)
        draw.text((x - 40, line_y - 52), f"{timestamp:.1f}s", fill=(155, 170, 200), font=body_font)
    image.save(destination, "PNG")



def _process_video(
    execution: PipelineExecution,
    source: Asset,
    source_path: str | Path,
    work: Path,
) -> list[Asset]:
    outputs: list[Asset] = []

    with _stage(execution.id, "metadata_extraction", {"asset_id": source.id}) as job:
        metadata = _probe(source_path)
        source_duration = float(metadata.get("duration_seconds") or 0)
        duration = source_duration
        with SessionLocal() as db:
            current = db.get(Asset, source.id)
            if current:
                current.metadata_json = {**(current.metadata_json or {}), **metadata}
                db.commit()
        report_path = work / "media-metadata.json"
        _save_json_report(report_path, metadata)
        report = _new_output(
            execution,
            source,
            work,
            "media-metadata.json",
            "derived_visualization",
            "application/json",
            {"report_type": "ffprobe", **metadata},
        )
        outputs.append(
            _finalize_derived_asset(
                report.id,
                report_path,
                [source.id],
                "extract_metadata",
                {"tool": "ffprobe", "schema_version": 2},
                execution.id,
            )
        )
        _update_job(job.id, 90, {"metadata_asset_id": report.id, "duration_seconds": duration})

    if execution.pipeline_type == "reindex_only":
        return outputs

    if execution.pipeline_type == "standard_media_ingestion":
        clip_mode = str((execution.parameters or {}).get("processed_clip_mode", "preview_30s"))
        clip_spec = _processed_clip_spec(clip_mode, source_duration)
        if clip_spec is not None:
            clip_filename, clip_seconds, clip_metadata = clip_spec
            with _stage(
                execution.id,
                "processed_clip",
                {"asset_id": source.id, "processed_clip_mode": clip_mode},
            ) as job:
                clip_path = work / clip_filename
                _create_processed_clip(source_path, clip_path, clip_seconds)
                clip = _new_output(
                    execution,
                    source,
                    work,
                    clip_filename,
                    "processed_clip",
                    "video/mp4",
                    clip_metadata,
                )
                outputs.append(
                    _finalize_derived_asset(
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
                _update_job(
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
                    _emit(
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
        quota = db.get(TenantQuota, execution.tenant_id)
        maximum_frames = (
            quota.max_frames_per_pipeline
            if quota is not None
            else settings.processing_max_frames_per_pipeline
        )
        execution_frame_prefix = (
            f"{execution.tenant_id}/derived/{source.id}/{execution.id}/frame-%"
        )
        used_without_current_frames = int(
            db.scalar(
                select(func.coalesce(func.sum(Asset.size_bytes), 0)).where(
                    Asset.tenant_id == execution.tenant_id,
                    Asset.status != AssetStatus.DELETED.value,
                    ~Asset.object_key.like(execution_frame_prefix),
                )
            )
            or 0
        )
        remaining_storage_bytes = (
            max(0, quota.max_storage_bytes - used_without_current_frames)
            if quota is not None
            else None
        )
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
    with _stage(
        execution.id,
        "frame_extraction",
        {
            "mode": frame_mode,
            "interval_seconds": frame_interval,
            "maximum_frames": maximum_frames,
        },
    ) as job:
        frame_artifacts, policy_summary = _extract_frames_for_policy(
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
            frame_assets = _finalize_frame_assets(
                execution,
                source,
                frame_artifacts,
                policy_summary,
                job.id,
            )
            outputs.extend(frame_assets)
            FRAME_ASSETS_CREATED.labels(frame_mode).inc(len(frame_assets))
        else:
            _update_job(job.id, 95, {"frame_count": 0, "frame_policy": policy_summary})

    if not frame_artifacts:
        with SessionLocal() as db:
            current = db.get(PipelineExecution, execution.id)
            if current:
                for stage_name in ("derived_images", "visualization"):
                    _emit(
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

    sampled_artifacts, sampled_assets = _sample_frame_set(frame_artifacts, frame_assets)
    sample_paths = [artifact.path for artifact in sampled_artifacts]
    sample_timestamps = [artifact.timestamp_seconds for artifact in sampled_artifacts]
    middle_index = len(frame_artifacts) // 2
    middle_frame_path = frame_artifacts[middle_index].path
    middle_frame_asset = frame_assets[middle_index]

    with _stage(execution.id, "derived_images", {"frame_asset_id": middle_frame_asset.id}) as job:
        generated = _derived_images(
            middle_frame_path,
            sample_paths,
            sample_timestamps,
            work,
        )
        definitions = [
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
            pending = _new_output(
                execution,
                source,
                work,
                filename,
                asset_type,
                media_type,
                transform_parameters,
            )
            finalized = _finalize_derived_asset(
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
            _update_job(job.id, int(position / len(definitions) * 95), {asset_type: finalized.id})

    if execution.pipeline_type == "standard_media_ingestion":
        with _stage(execution.id, "visualization", {"source_asset_id": source.id}) as job:
            timeline_path = work / "pipeline-timeline.png"
            _timeline_visualization(
                timeline_path,
                duration,
                sample_timestamps,
                len(outputs) + 1,
            )
            timeline = _new_output(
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
                _finalize_derived_asset(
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
            _update_job(job.id, 95, {"visualization_asset_id": timeline.id})

    return outputs

def _process_image(execution: PipelineExecution, source: Asset, source_path: Path, work: Path) -> list[Asset]:
    outputs: list[Asset] = []
    with _stage(execution.id, "metadata_extraction", {"asset_id": source.id}) as job:
        image = Image.open(source_path).convert("RGB")
        metadata = {"image": {"width": image.width, "height": image.height, "mode": image.mode}}
        with SessionLocal() as db:
            current = db.get(Asset, source.id)
            if current:
                current.metadata_json = {**(current.metadata_json or {}), **metadata}
                db.commit()
        _update_job(job.id, 95, metadata)

    with _stage(execution.id, "derived_images", {"asset_id": source.id}) as job:
        thumb_path = work / "thumbnail.webp"
        ImageOps.fit(
            Image.open(source_path).convert("RGB"),
            (settings.processing_thumbnail_width, settings.processing_thumbnail_height),
            method=Image.Resampling.LANCZOS,
        ).save(thumb_path, "WEBP", quality=84)
        thumbnail = _new_output(
            execution,
            source,
            work,
            thumb_path.name,
            "thumbnail",
            "image/webp",
            {"width": settings.processing_thumbnail_width, "height": settings.processing_thumbnail_height},
        )
        outputs.append(
            _finalize_derived_asset(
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
        _update_job(job.id, 95, {"thumbnail_asset_id": thumbnail.id})
    return outputs


def process_pipeline(execution_id: str) -> None:
    """Execute one pipeline exactly once at a time across all workers."""
    with _execution_lock(execution_id) as acquired:
        if not acquired:
            return
        _process_pipeline_locked(execution_id)


def _process_pipeline_locked(execution_id: str) -> None:
    """Execute a claimed media pipeline and persist every state transition."""
    metrics_started = False
    terminal_status = JobStatus.FAILED.value
    pipeline_type = "unknown"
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
            _emit(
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

            with _stage(execution_id, "verification", {"source_asset_id": source_id}) as job:
                with SessionLocal() as db:
                    execution = db.get(PipelineExecution, execution_id)
                    source = db.get(Asset, source_id)
                    if execution is None or source is None:
                        raise MediaProcessingError("Source disappeared during verification")
                    _check_cancel(db, execution)
                metadata = storage.head(source.object_key, source.bucket)
                if source.size_bytes and metadata["size_bytes"] != source.size_bytes:
                    raise MediaProcessingError(
                        f"Size mismatch: expected {source.size_bytes}, found {metadata['size_bytes']}"
                    )

                stream_large_video = (
                    source.media_type.startswith("video/")
                    and metadata["size_bytes"] >= settings.processing_stream_source_threshold_bytes
                )
                checksum: str | None = None
                if stream_large_video:
                    # FFmpeg reads the signed internal object URL and performs
                    # range requests. This avoids requiring a second 10 GB
                    # worker-local copy before processing begins.
                    source_path = storage.processing_url(source.object_key, source.bucket)
                    verification_strategy = "head_and_stream"
                else:
                    storage.download_file(source.object_key, local_source_path, source.bucket)
                    checksum = _sha256(local_source_path)
                    verification_strategy = "download_and_sha256"

                with SessionLocal() as db:
                    current = db.get(Asset, source.id)
                    if current:
                        current.size_bytes = metadata["size_bytes"]
                        current.etag = metadata.get("etag")
                        current.object_version = str(metadata.get("version_id") or "v1")
                        if checksum:
                            current.checksum_sha256 = checksum
                        current.metadata_json = {
                            **(current.metadata_json or {}),
                            "verification_strategy": verification_strategy,
                        }
                        db.commit()
                _update_job(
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

            if pipeline_type == "reindex_only":
                outputs: list[Asset] = []
            elif source.media_type.startswith("video/"):
                outputs = _process_video(execution, source, source_path, work)
            elif source.media_type.startswith("image/"):
                outputs = _process_image(execution, source, source_path, work)
            else:
                outputs = []

            with _stage(execution_id, "search_indexing", {"asset_count": len(outputs) + 1}) as job:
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
                            search_service.bulk_index(assets, refresh=False)
                            indexed_count += len(assets)
                    search_service.refresh()
                except Exception as exc:
                    # Search is a rebuildable projection. Keeping the pipeline
                    # successful preserves availability; API searches fall back
                    # to PostgreSQL and a reindex execution can repair the index.
                    degraded_error = str(exc)[:1000]
                _update_job(
                    job.id,
                    95,
                    {
                        "indexed_assets": indexed_count,
                        "search_degraded": degraded_error is not None,
                        "search_error": degraded_error,
                    },
                )

            with _stage(execution_id, "finalization", {"derived_asset_count": len(outputs)}) as job:
                with SessionLocal() as db:
                    execution = db.get(PipelineExecution, execution_id)
                    source = db.get(Asset, source_id)
                    if execution is None or source is None:
                        raise MediaProcessingError("Execution disappeared during finalization")
                    _check_cancel(db, execution)
                    source.status = AssetStatus.AVAILABLE.value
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
                    _emit(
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
                    db.add(
                        OutboxEvent(
                            tenant_id=execution.tenant_id,
                            aggregate_type="pipeline_execution",
                            aggregate_id=execution.id,
                            event_type="pipeline.completed",
                            payload=execution.result_summary,
                        )
                    )
                    tenant_id = execution.tenant_id
                    db.commit()
                _invalidate_asset_cache(tenant_id, [source_id, *[asset.id for asset in outputs]])
                _update_job(job.id, 99, {"status": "completed"})
            terminal_status = JobStatus.COMPLETED.value

    except PipelineCancelled as exc:
        terminal_status = JobStatus.CANCELLED.value
        with SessionLocal() as db:
            execution = db.get(PipelineExecution, execution_id)
            if execution:
                execution.status = JobStatus.CANCELLED.value
                execution.current_stage = "cancelled"
                execution.completed_at = utc_now()
                execution.error_message = str(exc)
                source = db.get(Asset, execution.source_asset_id) if execution.source_asset_id else None
                if source and source.status in {AssetStatus.VERIFYING.value, AssetStatus.PROCESSING.value}:
                    source.status = AssetStatus.AVAILABLE.value
                _emit(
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
                source = db.get(Asset, execution.source_asset_id) if execution.source_asset_id else None
                if source:
                    # The source object was durably uploaded before processing began.
                    # A derivative failure must not make the original media unavailable.
                    source.status = AssetStatus.AVAILABLE.value
                    source.metadata_json = {
                        **(source.metadata_json or {}),
                        "last_processing_error": str(exc)[:1000],
                        "last_failed_execution_id": execution.id,
                    }
                _emit(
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
