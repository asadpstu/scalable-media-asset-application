"""Large and hostile media through the real pipeline (FFmpeg, MinIO, PostgreSQL).

Long and high-resolution video, oversized and bomb images, corrupt and truncated
files, a storage outage mid-upload, a worker crash mid-run, and a full scratch
disk (a real ENOSPC on a 4 MiB tmpfs, see docker-compose.test.yml).
"""
from __future__ import annotations

import json
import os
import struct
import subprocess
import tempfile
import zlib
from pathlib import Path

import pytest
from botocore.exceptions import EndpointConnectionError
from sqlalchemy import func, select

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models import Asset, AssetStatus, JobStatus, PipelineExecution, ProcessingJob

TINY_DISK = Path("/var/tmp/tiny")


def _execution(tenant_id: str, source_id: str, **parameters) -> str:
    with SessionLocal() as db:
        row = PipelineExecution(tenant_id=tenant_id, source_asset_id=source_id, name="large media",
                                pipeline_type="standard_media_ingestion",
                                parameters={"processed_clip_mode": "preview_30s",
                                            "frame_extraction_mode": "representative", **parameters})
        db.add(row)
        db.commit()
        return row.id


def _ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], check=True, capture_output=True)


def _probe(path: Path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
                         check=True, capture_output=True, text=True).stdout
    return json.loads(out)


def _state(execution_id: str) -> tuple[PipelineExecution, list[Asset]]:
    with SessionLocal() as db:
        execution = db.get(PipelineExecution, execution_id)
        db.expunge(execution)
        # every row the pipeline created for this source, finished or left pending
        derived = list(db.scalars(select(Asset).where(
            Asset.metadata_json["source_asset_id"].as_string() == execution.source_asset_id)))
        for row in derived:
            db.expunge(row)
        return execution, derived


def _run(execution_id: str) -> None:
    """Run as the worker does, returning normally for handled failures."""
    from app.processing.pipeline import run_locked

    try:
        run_locked(execution_id)
    except Exception:
        pass  # the pipeline persisted its own status; the tests assert on that


def _worker_schedules_retry(execution_id: str, exc: BaseException) -> None:
    """What the Celery task does for a transient failure before the broker redelivers it."""
    from app.workers.tasks import _transition

    _transition(execution_id, JobStatus.RETRYING.value, "pipeline.retrying",
                {"status": "retrying", "error": str(exc)[:200], "error_class": "transient"})


def _source_of(execution_id: str) -> Asset:
    with SessionLocal() as db:
        source = db.get(Asset, db.get(PipelineExecution, execution_id).source_asset_id)
        db.expunge(source)
        return source


def _leftover_scratch(execution_id: str) -> list[str]:
    root = Path(tempfile.gettempdir())
    return [p.name for p in root.glob(f"media-{execution_id[:8]}-*")]


def test_two_hour_video_costs_the_same_as_a_short_one(admin, tmp_path: Path) -> None:
    video = tmp_path / "long.mp4"
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=160x90:rate=1:duration=7200", "-c:v", "libx264",
            "-preset", "ultrafast", "-g", "300", "-pix_fmt", "yuv420p", str(video))
    assert float(_probe(video)["format"]["duration"]) >= 7199
    source = admin.register("long.mp4", video.read_bytes(), asset_type="raw_video", media_type="video/mp4")
    execution_id = _execution(admin.tenant_id, source["id"])
    _run(execution_id)
    execution, derived = _state(execution_id)
    assert execution.status == JobStatus.COMPLETED.value, execution.error_message
    clip = next(a for a in derived if a.asset_type == "processed_clip")
    with tempfile.NamedTemporaryFile(suffix=".mp4") as local:
        from app.processing.persistence import storage

        storage.download_file(clip.object_key, Path(local.name), clip.bucket, clip.object_version)
        assert 29 <= float(_probe(Path(local.name))["format"]["duration"]) <= 31, "preview stays 30 s"
    frames = [a for a in derived if a.asset_type == "extracted_frame"]
    assert len(frames) == get_settings().processing_frame_count, "representative frames do not scale with length"
    assert _source_of(execution_id).metadata_json["duration_seconds"] >= 7199
    assert not _leftover_scratch(execution_id)


def test_4k_video_produces_bounded_renditions(admin, tmp_path: Path) -> None:
    video = tmp_path / "uhd.mp4"
    _ffmpeg("-f", "lavfi", "-i", "testsrc2=size=3840x2160:rate=2:duration=2", "-c:v", "libx264",
            "-preset", "ultrafast", "-pix_fmt", "yuv420p", str(video))
    source = admin.register("uhd.mp4", video.read_bytes(), asset_type="raw_video", media_type="video/mp4")
    execution_id = _execution(admin.tenant_id, source["id"], processed_clip_mode="preview_3s")
    _run(execution_id)
    execution, derived = _state(execution_id)
    assert execution.status == JobStatus.COMPLETED.value, execution.error_message
    clip = next(a for a in derived if a.asset_type == "processed_clip")
    from app.processing.persistence import storage

    with tempfile.NamedTemporaryFile(suffix=".mp4") as local:
        storage.download_file(clip.object_key, Path(local.name), clip.bucket, clip.object_version)
        stream = next(s for s in _probe(Path(local.name))["streams"] if s["codec_type"] == "video")
        assert stream["width"] == get_settings().processing_clip_max_width, "downscaled, never a second 4K copy"
        assert stream["height"] == 1080
    thumbnail = next(a for a in derived if a.asset_type == "thumbnail")
    assert thumbnail.size_bytes < 200_000


def test_video_above_the_frame_pixel_limit_is_refused_before_decoding(admin, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(get_settings(), "processing_max_video_pixels", 1_000_000)
    video = tmp_path / "hd.mp4"
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=1920x1080:rate=2:duration=1", "-pix_fmt", "yuv420p", str(video))
    source = admin.register("hd.mp4", video.read_bytes(), asset_type="raw_video", media_type="video/mp4")
    execution_id = _execution(admin.tenant_id, source["id"])
    _run(execution_id)
    execution, derived = _state(execution_id)
    assert execution.status == JobStatus.FAILED.value
    assert "1920x1080" in execution.error_message and "limit" in execution.error_message
    assert [a.asset_type for a in derived] == ["derived_visualization"] or not derived, "nothing decoded"
    assert _source_of(execution_id).status == AssetStatus.AVAILABLE.value, "the source is not left 'processing'"


def test_large_image_is_thumbnailed_and_an_oversized_one_refused(admin, tmp_path: Path) -> None:
    big = tmp_path / "big.jpg"
    _ffmpeg("-f", "lavfi", "-i", "testsrc2=size=6000x4000", "-frames:v", "1", str(big))  # 24 MP
    source = admin.register("big.jpg", big.read_bytes(), asset_type="raw_image", media_type="image/jpeg")
    ok = _execution(admin.tenant_id, source["id"])
    _run(ok)
    execution, derived = _state(ok)
    assert execution.status == JobStatus.COMPLETED.value, execution.error_message
    assert any(a.asset_type == "thumbnail" for a in derived)

    huge = tmp_path / "huge.jpg"
    _ffmpeg("-f", "lavfi", "-i", "color=c=navy:s=12000x9000", "-frames:v", "1", str(huge))  # 108 MP
    refused_source = admin.register("huge.jpg", huge.read_bytes(), asset_type="raw_image", media_type="image/jpeg")
    refused = _execution(admin.tenant_id, refused_source["id"])
    _run(refused)
    execution, derived = _state(refused)
    assert execution.status == JobStatus.FAILED.value
    assert "12000x9000" in execution.error_message and not derived


def _png_header_only(width: int, height: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(b"\x00" * 64)) + chunk(b"IEND", b"")


def test_decompression_bomb_is_refused_without_allocating_it(admin) -> None:
    bomb = _png_header_only(60_000, 60_000)  # 3.6 billion pixels declared in a ~100-byte file
    source = admin.register("bomb.png", bomb, asset_type="raw_image", media_type="image/png")
    execution_id = _execution(admin.tenant_id, source["id"])
    _run(execution_id)
    execution, derived = _state(execution_id)
    assert execution.status == JobStatus.FAILED.value
    assert "pixels" in execution.error_message and not derived


@pytest.mark.parametrize("damage", ["random_bytes", "truncated"])
def test_corrupt_video_fails_permanently_and_cleanly(admin, tmp_path: Path, damage: str) -> None:
    if damage == "random_bytes":
        body = os.urandom(256 * 1024)
    else:
        video = tmp_path / "whole.mp4"
        _ffmpeg("-f", "lavfi", "-i", "testsrc=size=320x180:rate=10:duration=4", "-pix_fmt", "yuv420p", str(video))
        whole = video.read_bytes()
        body = whole[: len(whole) // 2]  # moov atom lost
    source = admin.register(f"{damage}.mp4", body, asset_type="raw_video", media_type="video/mp4")
    execution_id = _execution(admin.tenant_id, source["id"])
    from app.processing.pipeline import classify, run_locked

    with pytest.raises(Exception) as raised:
        run_locked(execution_id)
    assert classify(raised.value) == "permanent", "retrying a broken file cannot help"
    execution, derived = _state(execution_id)
    assert execution.status == JobStatus.FAILED.value and "ffprobe" in execution.error_message
    assert not derived and not _leftover_scratch(execution_id)
    assert _source_of(execution_id).status == AssetStatus.AVAILABLE.value


def test_storage_outage_mid_upload_retries_without_duplicate_outputs(admin, tmp_path: Path, monkeypatch) -> None:
    from app.processing import persistence
    from app.processing.pipeline import classify, run_locked

    video = tmp_path / "clip.mp4"
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=320x180:rate=10:duration=3", "-pix_fmt", "yuv420p", str(video))
    source = admin.register("clip.mp4", video.read_bytes(), asset_type="raw_video", media_type="video/mp4")
    execution_id = _execution(admin.tenant_id, source["id"], processed_clip_mode="preview_3s")
    real_upload = persistence.storage.upload_file
    calls = {"n": 0}

    def flaky_upload(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 3:  # the third output upload hits a storage outage
            raise EndpointConnectionError(endpoint_url="http://test-minio:9000")
        return real_upload(*args, **kwargs)

    monkeypatch.setattr(persistence.storage, "upload_file", flaky_upload)
    with pytest.raises(Exception) as raised:
        run_locked(execution_id)
    assert classify(raised.value) == "transient"
    _worker_schedules_retry(execution_id, raised.value)
    monkeypatch.setattr(persistence.storage, "upload_file", real_upload)
    run_locked(execution_id)  # the redelivered retry
    execution, derived = _state(execution_id)
    assert execution.status == JobStatus.COMPLETED.value, execution.error_message
    names = [a.filename for a in derived if a.status != "deleted"]
    assert len(names) == len(set(names)), f"duplicate outputs after retry: {sorted(names)}"


class _WorkerCrash(BaseException):
    """Stands in for SIGKILL: escapes every ``except Exception`` handler."""


def test_worker_crash_mid_run_resumes_without_duplicates(admin, tmp_path: Path, monkeypatch) -> None:
    from app.processing import pipeline

    video = tmp_path / "crash.mp4"
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=320x180:rate=10:duration=3", "-pix_fmt", "yuv420p", str(video))
    source = admin.register("crash.mp4", video.read_bytes(), asset_type="raw_video", media_type="video/mp4")
    execution_id = _execution(admin.tenant_id, source["id"], processed_clip_mode="preview_3s")
    real_render = pipeline.render_derived_images

    def crash(*_args, **_kwargs):
        raise _WorkerCrash()

    monkeypatch.setattr(pipeline, "render_derived_images", crash)
    with pytest.raises(_WorkerCrash):
        pipeline.run_locked(execution_id)
    execution, _ = _state(execution_id)
    assert execution.status == JobStatus.RUNNING.value, "a crash leaves durable 'running' for redelivery"
    monkeypatch.setattr(pipeline, "render_derived_images", real_render)
    pipeline.run_locked(execution_id)  # Celery redelivers the unacknowledged task
    execution, derived = _state(execution_id)
    assert execution.status == JobStatus.COMPLETED.value, execution.error_message
    clips = [a for a in derived if a.asset_type == "processed_clip" and a.status != "deleted"]
    assert len(clips) == 1, "the clip produced before the crash is not produced twice"
    with SessionLocal() as db:
        resumed = db.scalar(select(func.count()).select_from(ProcessingJob).where(
            ProcessingJob.execution_id == execution_id, ProcessingJob.stage == "derived_images"))
    assert resumed == 2, "the interrupted stage ran again, the others were not repeated needlessly"


def test_full_scratch_disk_is_retried_not_failed(admin, tmp_path: Path, monkeypatch) -> None:
    from app.processing.pipeline import classify, run_locked

    assert TINY_DISK.is_dir(), "run inside docker-compose.test.yml (it mounts a 4 MiB tmpfs here)"
    video = tmp_path / "disk.mp4"
    _ffmpeg("-f", "lavfi", "-i", "testsrc=size=640x360:rate=25:duration=4", "-pix_fmt", "yuv420p", str(video))
    source = admin.register("disk.mp4", video.read_bytes(), asset_type="raw_video", media_type="video/mp4")
    execution_id = _execution(admin.tenant_id, source["id"], processed_clip_mode="preview_3s")
    monkeypatch.setattr(tempfile, "tempdir", str(TINY_DISK))
    filler = TINY_DISK / "filler"
    free = os.statvfs(TINY_DISK).f_bavail * os.statvfs(TINY_DISK).f_frsize
    filler.write_bytes(b"\0" * max(0, free - 64 * 1024))  # leave 64 KiB: the source does not fit
    try:
        with pytest.raises(Exception) as raised:
            run_locked(execution_id)
        assert classify(raised.value) == "transient", f"disk full is environmental: {raised.value!r}"
        assert not _leftover_scratch(execution_id), "partial scratch files are removed"
        _worker_schedules_retry(execution_id, raised.value)
        execution, _ = _state(execution_id)
        assert execution.status == JobStatus.RETRYING.value
    finally:
        filler.unlink(missing_ok=True)
    run_locked(execution_id)  # space is back: the retry completes
    execution, derived = _state(execution_id)
    assert execution.status == JobStatus.COMPLETED.value, execution.error_message
    names = [a.filename for a in derived if a.status != "deleted"]
    assert len(names) == len(set(names))


def test_ffmpeg_reporting_enospc_is_classified_as_disk_full() -> None:
    from app.processing.errors import WorkerDiskFull
    from app.processing.pipeline import classify
    from app.processing.toolchain import run_media_command

    with pytest.raises(WorkerDiskFull) as raised:
        run_media_command(["sh", "-c", "echo 'av_interleaved_write_frame(): No space left on device' >&2; exit 1"])
    assert classify(raised.value) == "transient"
    with pytest.raises(Exception) as other:
        run_media_command(["sh", "-c", "echo 'Invalid data found when processing input' >&2; exit 1"])
    assert classify(other.value) == "permanent"
