"""FFmpeg/FFprobe invocation and container-level media helpers.

All commands are argv lists (never a shell) executed through
:func:`app.processing.workload.supervised_run`, so they are timed out,
cancellable and terminated by process group.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any

from app.core.config import get_settings

from .errors import MediaProcessingError, WorkerDiskFull
from .workload import supervised_run

settings = get_settings()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


# Inputs are always files the worker downloaded to its scratch disk. FFmpeg would otherwise
# follow URLs found inside a crafted upload (an HLS/DASH playlist, a concat list, a RIST or
# HTTP reference) and open network connections from the worker: server-side request forgery,
# and the only route into networked code such as librist's mbedTLS. "file" is all we need.
INPUT_PROTOCOLS = "file"


def restrict_input_protocols(command: list[str]) -> list[str]:
    """Return ``command`` with every FFmpeg/FFprobe input limited to local files.

    ffprobe takes one input, so the option goes right after the binary. In FFmpeg an input
    option applies to the next ``-i`` only, so it is inserted before every one of them.
    """
    if not command or Path(command[0]).name not in {"ffmpeg", "ffprobe"}:
        return list(command)
    if Path(command[0]).name == "ffprobe":
        return [command[0], "-protocol_whitelist", INPUT_PROTOCOLS, *command[1:]]
    restricted = [command[0]]
    for argument in command[1:]:
        if argument == "-i":
            restricted.extend(["-protocol_whitelist", INPUT_PROTOCOLS])
        restricted.append(argument)
    return restricted


def run_media_command(command: list[str], timeout: int = 180) -> subprocess.CompletedProcess[str]:
    """Run a media command (argv list, no shell) in a supervised process group.

    FFmpeg/FFprobe inputs are always restricted to local files (see INPUT_PROTOCOLS).
    """
    command = restrict_input_protocols(command)
    try:
        result = supervised_run(command, timeout)
    except subprocess.TimeoutExpired as exc:
        raise MediaProcessingError(f"Command timed out after {timeout}s ({command[0]})") from exc
    if result.returncode != 0:
        message = result.stderr.strip()[-2000:] or result.stdout.strip()[-2000:]
        if "No space left on device" in message or "Disk quota exceeded" in message:
            raise WorkerDiskFull(f"Worker scratch disk full during {command[0]}: {message[-300:]}")
        raise MediaProcessingError(f"Command failed ({command[0]}): {message}")
    return result


def probe_media(path: str | Path) -> dict[str, Any]:
    result = run_media_command(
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
    video_stream: dict[str, Any] = next(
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
    declared_frames_raw: str | int | None = video_stream.get("nb_frames")
    try:
        declared_frame_count = int(declared_frames_raw) if declared_frames_raw is not None and declared_frames_raw != "N/A" else 0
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



def save_json_report(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


def extract_frame(source: str | Path, destination: Path, timestamp: float) -> None:
    run_media_command(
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


def create_processed_clip(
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
            # browser derivative: never wider than the cap (never upscaled); originals stay downloadable
            "-vf",
            f"scale='min({settings.processing_clip_max_width},iw)':-2",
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
    run_media_command(command, timeout=timeout)


def processed_clip_spec(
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
                "requested_duration_seconds": None,  # numeric field: clip_mode says "full"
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


