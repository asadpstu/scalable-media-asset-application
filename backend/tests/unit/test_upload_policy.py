"""Regression tests for large-file and delivery policy helpers."""

from app.services.uploads import adaptive_part_size as _adaptive_part_size


def test_adaptive_part_size_increases_for_large_files() -> None:
    mib = 1024 * 1024
    gib = 1024 * mib
    assert _adaptive_part_size(100 * mib) == 8 * mib
    assert _adaptive_part_size(1 * gib) == 16 * mib
    assert _adaptive_part_size(3 * gib) == 32 * mib
    assert _adaptive_part_size(10 * gib) == 64 * mib


def test_adaptive_part_size_stays_within_s3_part_limit() -> None:
    ten_gib = 10 * 1024**3
    part_size = _adaptive_part_size(ten_gib)
    assert (ten_gib + part_size - 1) // part_size < 10_000
