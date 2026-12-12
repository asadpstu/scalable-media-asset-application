"""HTTP conditional-request helpers (RFC 9110 §8.8.3, §13).

An entity tag identifies one revision of a resource. It is derived from the row's
id and ``updated_at`` (bumped on every write), so it needs no extra column.
"""
from __future__ import annotations

import hashlib
from datetime import datetime

from app.core.errors import PreconditionFailed


def entity_tag(resource_id: str, updated_at: datetime) -> str:
    revision = round(updated_at.timestamp() * 1_000_000)
    return '"' + hashlib.sha256(f"{resource_id}:{revision}".encode()).hexdigest()[:20] + '"'


def _tags(header: str) -> set[str]:
    return {tag.strip().removeprefix("W/") for tag in header.split(",") if tag.strip()}


def require_match(if_match: str | None, current: str) -> None:
    """Optimistic concurrency: refuse a write based on a stale representation (412)."""
    if if_match is None:
        return
    tags = _tags(if_match)
    if "*" not in tags and current not in tags:
        raise PreconditionFailed(
            "The resource changed since you read it; fetch it again and reapply your change",
            code="stale_entity_tag",
        )


def not_modified(if_none_match: str | None, current: str) -> bool:
    return if_none_match is not None and (current in _tags(if_none_match) or "*" in _tags(if_none_match))
