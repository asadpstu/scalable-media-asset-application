"""Frame extraction modes, cardinality guards, and real FFmpeg behavior."""
import shutil
import subprocess
from pathlib import Path

import pytest

from app.processing.errors import MediaProcessingError
from app.processing.frames import extract_frames_for_policy as _extract_frames_for_policy
from app.processing.frames import frame_count_estimate as _frame_count_estimate
from app.processing.toolchain import probe_media as _probe
from app.schemas import PipelineCreate, UploadCreate

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")


def _make_video(path: Path, duration: int = 2, fps: int = 5) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc=size=320x180:rate={fps}:duration={duration}",
            "-pix_fmt",
            "yuv420p",
            str(path),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def test_all_frame_modes_produce_expected_real_files(tmp_path: Path) -> None:
    source = tmp_path / "source.mp4"
    _make_video(source)
    metadata = _probe(source)
    duration = float(metadata["duration_seconds"])
    frame_rate = float(metadata["video"]["frame_rate"])
    declared = metadata["video"]["declared_frame_count"]
    cases = {
        "representative": (None, 3),
        "every_second": (None, 2),
        "custom_interval": (0.5, 4),
        "every_frame": (None, 10),
        "none": (None, 0),
    }
    for mode, (interval, expected) in cases.items():
        artifacts, summary = _extract_frames_for_policy(
            source,
            tmp_path / mode,
            mode=mode,
            duration=duration,
            frame_rate=frame_rate,
            declared_frame_count=declared,
            interval_seconds=interval,
            representative_count=3,
            maximum_frames=100,
        )
        assert len(artifacts) == expected
        assert summary["actual_frame_count"] == expected
        assert all(item.path.exists() and item.path.stat().st_size > 0 for item in artifacts)


def test_dense_policy_is_rejected_before_unbounded_extraction(tmp_path: Path) -> None:
    source = tmp_path / "source.mp4"
    _make_video(source, duration=3, fps=10)
    with pytest.raises(MediaProcessingError, match="tenant limit"):
        _extract_frames_for_policy(
            source,
            tmp_path / "rejected",
            mode="every_frame",
            duration=3.0,
            frame_rate=10.0,
            declared_frame_count=30,
            interval_seconds=None,
            representative_count=3,
            maximum_frames=20,
        )
    assert not list((tmp_path / "rejected").glob("*.jpg"))


def test_custom_interval_requires_a_positive_value() -> None:
    with pytest.raises(ValueError, match="frame_interval_seconds"):
        UploadCreate(
            filename="video.mp4",
            media_type="video/mp4",
            asset_type="raw_video",
            size_bytes=1024,
            frame_extraction_mode="custom_interval",
        )
    with pytest.raises(ValueError, match="frame_interval_seconds"):
        PipelineCreate(
            source_asset_id="00000000-0000-0000-0000-000000000000",
            frame_extraction_mode="custom_interval",
        )


def test_cardinality_estimation() -> None:
    assert _frame_count_estimate("representative", 60, 30, None, 3) == 3
    assert _frame_count_estimate("every_second", 2.1, 30, None, 3) == 3
    assert _frame_count_estimate("custom_interval", 10, 30, 2.5, 3) == 4
    assert _frame_count_estimate("every_frame", 2, 5, None, 3, 10) == 10
    assert _frame_count_estimate("none", 60, 30, None, 3) == 0


def test_dense_frame_policies_use_isolated_large_queue() -> None:
    from types import SimpleNamespace

    from app.workers.tasks import queue_for_execution

    source = SimpleNamespace(size_bytes=1)
    for parameters in (
        {"frame_extraction_mode": "every_frame"},
        {"frame_extraction_mode": "every_second"},
        {"frame_extraction_mode": "custom_interval", "frame_interval_seconds": 0.5},
    ):
        execution = SimpleNamespace(parameters=parameters)
        assert queue_for_execution(execution, source) == "media-large"

    representative = SimpleNamespace(
        parameters={"frame_extraction_mode": "representative", "processed_clip_mode": "preview_30s"}
    )
    assert queue_for_execution(representative, source) == "media"


def test_dense_policy_rejects_estimated_storage_over_budget(tmp_path: Path) -> None:
    source = tmp_path / "source.mp4"
    _make_video(source, duration=2, fps=5)
    with pytest.raises(MediaProcessingError, match="storage budget"):
        _extract_frames_for_policy(
            source,
            tmp_path / "quota-rejected",
            mode="every_frame",
            duration=2.0,
            frame_rate=5.0,
            declared_frame_count=10,
            interval_seconds=None,
            representative_count=3,
            maximum_frames=100,
            maximum_output_bytes=1,
        )
