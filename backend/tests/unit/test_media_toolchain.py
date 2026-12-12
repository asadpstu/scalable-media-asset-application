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


def test_media_commands_only_open_local_files() -> None:
    from app.processing.toolchain import restrict_input_protocols

    probe = restrict_input_protocols(["ffprobe", "-v", "error", "in.mp4"])
    assert probe[:3] == ["ffprobe", "-protocol_whitelist", "file"]
    two_inputs = restrict_input_protocols(["ffmpeg", "-y", "-i", "a.mp4", "-i", "b.wav", "out.mp4"])
    assert two_inputs == ["ffmpeg", "-y", "-protocol_whitelist", "file", "-i", "a.mp4",
                          "-protocol_whitelist", "file", "-i", "b.wav", "out.mp4"]
    assert restrict_input_protocols(["/usr/bin/ffmpeg", "-i", "a"])[1:3] == ["-protocol_whitelist", "file"]
    assert restrict_input_protocols(["convert", "-i", "a"]) == ["convert", "-i", "a"]


def test_media_inputs_can_never_open_network_connections(tmp_path: Path) -> None:
    """Real FFprobe against a local listener: unrestricted, a network input connects; through
    run_media_command it is refused before any connection, and so is a playlist pointing there.
    (FFmpeg 7.1 already declines network segments in a local playlist; the whitelist makes the
    guarantee independent of each demuxer's own rules.)"""
    import socket
    import threading

    import pytest

    from app.processing.errors import MediaProcessingError
    from app.processing.toolchain import probe_media
    from app.processing.workload import supervised_run

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(4)
    server.settimeout(0.2)
    connections: list[int] = []
    stop = threading.Event()

    def accept() -> None:
        while not stop.is_set():
            try:
                client, _ = server.accept()
            except OSError:
                continue
            connections.append(1)
            client.close()

    listener = threading.Thread(target=accept, daemon=True)
    listener.start()
    url = f"http://127.0.0.1:{server.getsockname()[1]}/clip.mp4"
    playlist = tmp_path / "upload.m3u8"
    playlist.write_text(f"#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2.0,\n{url}\n#EXT-X-ENDLIST\n")
    try:
        # control: without the restriction FFprobe does connect, so the listener works
        supervised_run(["ffprobe", "-v", "error", "-rw_timeout", "2000000", url], 20)
        assert connections, "control failed: unrestricted ffprobe should have connected"
        connections.clear()

        for source in (url, str(playlist)):
            with pytest.raises(MediaProcessingError):
                probe_media(source)
        assert not connections, "a restricted media command opened a network connection"
    finally:
        stop.set()
        listener.join(timeout=2)
        server.close()
