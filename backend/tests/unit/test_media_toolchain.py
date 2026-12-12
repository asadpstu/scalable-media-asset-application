"""Regression tests for actual FFmpeg and Pillow outputs used by workers."""
from pathlib import Path

from PIL import Image

from app.processing.renditions import render_derived_images as _derived_images
from app.processing.renditions import render_timeline as _timeline_visualization


def test_derived_images_and_visualization_are_real_files(tmp_path: Path) -> None:
    frames: list[Path] = []
    for index, color in enumerate(((80, 20, 20), (20, 80, 20), (20, 20, 80))):
        path = tmp_path / f"frame-{index}.jpg"
        Image.new("RGB", (640, 360), color).save(path, "JPEG")
        frames.append(path)

    generated = _derived_images(frames[1], frames, [1.0, 2.0, 3.0], tmp_path)
    for key in ("crop", "thumbnail", "annotated", "contact_sheet"):
        output = generated[key]
        assert isinstance(output, Path)
        assert output.exists() and output.stat().st_size > 0

    timeline = tmp_path / "timeline.png"
    _timeline_visualization(timeline, 4.0, [1.0, 2.0, 3.0], 8)
    assert timeline.exists() and timeline.stat().st_size > 0


def test_processed_clip_modes_resolve_expected_durations() -> None:
    from app.processing.toolchain import processed_clip_spec as _processed_clip_spec

    assert _processed_clip_spec("preview_3s", 120.0) == (
        "processed-preview-3s.mp4",
        3.0,
        {
            "clip_mode": "preview_3s",
            "requested_duration_seconds": 3,
            "duration_seconds": 3.0,
            "purpose": "browser_preview",
        },
    )
    assert _processed_clip_spec("preview_30s", 12.5) == (
        "processed-preview-30s.mp4",
        12.5,
        {
            "clip_mode": "preview_30s",
            "requested_duration_seconds": 30,
            "duration_seconds": 12.5,
            "purpose": "browser_preview",
        },
    )
    full = _processed_clip_spec("full", 90.25)
    assert full is not None
    assert full[0] == "processed-full.mp4"
    assert full[1] is None
    assert full[2]["purpose"] == "full_duration_optimized_copy"
    # every clip writes requested_duration_seconds with one type, or search refuses the document
    assert full[2]["requested_duration_seconds"] is None and full[2]["clip_mode"] == "full"
    assert _processed_clip_spec("none", 90.25) is None
