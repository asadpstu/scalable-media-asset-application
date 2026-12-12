"""Frame-extraction policies: cardinality estimates, guards and FFmpeg runs."""
from __future__ import annotations

import math
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from app.core.config import get_settings
from app.core.metrics import FRAME_EXTRACTION_REJECTIONS

from .errors import MediaProcessingError
from .toolchain import extract_frame, run_media_command

if TYPE_CHECKING:
    from app.models import Asset

settings = get_settings()


@dataclass(frozen=True)
class FrameArtifact:
    """One extracted frame and its lineage metadata."""

    path: Path
    frame_index: int
    timestamp_seconds: float
    timestamp_is_estimated: bool = False


def frame_count_estimate(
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


def representative_timestamps(duration: float, count: int) -> list[float]:
    if duration > 0.1:
        return [
            max(0.0, min(duration - 0.05, duration * (index + 1) / (count + 1)))
            for index in range(count)
        ]
    return [0.0 for _ in range(count)]


def extract_frames_for_policy(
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
    estimate = frame_count_estimate(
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
            extract_frame(source, estimate_path, max(0.0, duration / 2))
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
        timestamps = representative_timestamps(duration, representative_count)
        artifacts: list[FrameArtifact] = []
        for index, timestamp in enumerate(timestamps, start=1):
            path = output_dir / f"frame-{index:08d}.jpg"
            extract_frame(source, path, timestamp)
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
    run_media_command(command, timeout=timeout)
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



def sample_frame_set(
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
