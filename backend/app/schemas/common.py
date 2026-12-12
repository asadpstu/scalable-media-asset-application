"""Shared schema primitives."""
from __future__ import annotations

from typing import Literal, TypeAlias

from pydantic import BaseModel

ProcessedClipMode: TypeAlias = Literal["preview_3s", "preview_30s", "full", "none"]
FrameExtractionMode: TypeAlias = Literal["representative", "every_second", "custom_interval", "every_frame", "none"]


def normalize_email(value: str) -> str:
    normalized = value.strip().lower()
    local, _, domain = normalized.partition("@")
    if not local or not domain or "." not in domain or " " in normalized:
        raise ValueError("a valid email address is required")
    return normalized


class ProblemDetail(BaseModel):
    """RFC 9457 problem details with a stable machine-readable ``code``."""

    type: str
    title: str
    status: int
    detail: str
    instance: str
    code: str
    retryable: bool = False
    request_id: str | None = None
    errors: list[dict] | None = None
