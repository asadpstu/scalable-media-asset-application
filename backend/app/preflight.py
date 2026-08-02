"""Fail-fast startup validation for API, schema, and media tooling."""
from __future__ import annotations

import shutil
import subprocess
from collections import Counter
from io import BytesIO

from fastapi import status
from PIL import Image, features

from . import models  # noqa: F401  # Ensure every model is registered.
from .db import Base
from .main import app


def validate_index_names() -> None:
    """Reject duplicate SQLAlchemy index names before Alembic executes DDL."""
    names = [
        index.name
        for table in Base.metadata.sorted_tables
        for index in table.indexes
        if index.name is not None
    ]
    duplicates = sorted(name for name, count in Counter(names).items() if count > 1)
    if duplicates:
        raise RuntimeError(f"Duplicate SQLAlchemy index names: {duplicates}")


def validate_foreign_keys() -> None:
    """Force SQLAlchemy to resolve every declared foreign-key target."""
    for table in Base.metadata.sorted_tables:
        for foreign_key in table.foreign_keys:
            _ = foreign_key.column


def validate_no_content_routes() -> None:
    """Ensure HTTP 204 routes have no response model or serialized body contract."""
    invalid: list[str] = []
    for route in app.routes:
        if getattr(route, "status_code", None) != status.HTTP_204_NO_CONTENT:
            continue
        if getattr(route, "response_model", None) is not None:
            invalid.append(f"{route.path}: response_model must be None")
        response_class = getattr(route, "response_class", None)
        if getattr(response_class, "__name__", "") != "Response":
            invalid.append(f"{route.path}: response_class must be Response")
    if invalid:
        raise RuntimeError("Invalid HTTP 204 route declarations: " + "; ".join(invalid))


def validate_openapi() -> None:
    """Generate the complete OpenAPI document to detect invalid route schemas."""
    document = app.openapi()
    if not document.get("paths"):
        raise RuntimeError("OpenAPI generation produced no paths")


def validate_media_toolchain() -> None:
    """Verify binaries and image codecs required by real processing workers."""
    for binary in ("ffmpeg", "ffprobe"):
        path = shutil.which(binary)
        if not path:
            raise RuntimeError(f"Required media binary is missing: {binary}")
        subprocess.run(
            [path, "-version"],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
    if not features.check("webp"):
        raise RuntimeError("Pillow WebP support is required for thumbnail generation")
    buffer = BytesIO()
    Image.new("RGB", (8, 8), (20, 40, 80)).save(buffer, "WEBP")
    if not buffer.getvalue():
        raise RuntimeError("Pillow WebP smoke test produced an empty image")


def main() -> None:
    """Run all startup checks and fail before migrations with a precise message."""
    validate_index_names()
    validate_foreign_keys()
    validate_no_content_routes()
    validate_openapi()
    validate_media_toolchain()
    print(
        f"[preflight] API loaded: {len(app.routes)} routes; "
        f"{len(Base.metadata.tables)} tables; OpenAPI and media toolchain valid."
    )


if __name__ == "__main__":
    main()
