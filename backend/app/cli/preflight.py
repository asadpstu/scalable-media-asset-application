"""Fail-fast startup validation for schema metadata, routes and media tooling."""
from __future__ import annotations

import shutil
import subprocess
from collections import Counter
from io import BytesIO

from PIL import Image, features

import app.models  # noqa: F401  (register every table)
from app.db.base import Base


def validate_index_names() -> None:
    names = [index.name for table in Base.metadata.sorted_tables for index in table.indexes if index.name]
    duplicates = sorted(name for name, count in Counter(names).items() if count > 1)
    if duplicates:
        raise RuntimeError(f"Duplicate SQLAlchemy index names: {duplicates}")


def validate_foreign_keys() -> None:
    for table in Base.metadata.sorted_tables:
        for foreign_key in table.foreign_keys:
            _ = foreign_key.column


def validate_routes() -> int:
    from app.main import app

    paths = app.openapi().get("paths") or {}
    if not paths:
        raise RuntimeError("OpenAPI generation produced no paths")
    invalid = [
        f"{method.upper()} {path}: 204 responses must not declare a body"
        for path, item in paths.items()
        for method, operation in item.items()
        if "content" in operation.get("responses", {}).get("204", {})
    ]
    if invalid:
        raise RuntimeError("; ".join(invalid))
    return sum(len(item) for item in paths.values())


def validate_media_toolchain() -> None:
    for binary in ("ffmpeg", "ffprobe"):
        path = shutil.which(binary)
        if not path:
            raise RuntimeError(f"Required media binary is missing: {binary}")
        subprocess.run([path, "-version"], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
    if not features.check("webp"):
        raise RuntimeError("Pillow WebP support is required for thumbnails")
    buffer = BytesIO()
    Image.new("RGB", (8, 8), (20, 40, 80)).save(buffer, "WEBP")
    if not buffer.getvalue():
        raise RuntimeError("Pillow WebP smoke test produced an empty image")


def main() -> None:
    validate_index_names()
    validate_foreign_keys()
    routes = validate_routes()
    validate_media_toolchain()
    print(f"[preflight] {routes} operations; {len(Base.metadata.tables)} tables; OpenAPI and media toolchain valid.")


if __name__ == "__main__":
    main()
