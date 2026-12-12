"""Server-side content verification.

A client-declared SHA-256 is a claim, not proof: S3 object metadata set at upload
start and the value in a registration request both come from the client. The only
evidence that stored bytes match a checksum is hashing those bytes. Objects up to
``CHECKSUM_INLINE_MAX_BYTES`` are hashed inside the request that completes or
registers them; larger objects stay ``verifying`` (never downloadable) until a
worker has streamed and hashed them (``integrity_check`` or the ingestion pipeline).
"""
from __future__ import annotations

from app.core.config import get_settings
from app.core.errors import Conflict
from app.infra.storage import StorageService


def hash_inline(storage: StorageService, key: str, bucket: str, version: str | None, size_bytes: int) -> str | None:
    """SHA-256 of the stored object when it is small enough to hash now, else ``None`` (deferred)."""
    if size_bytes > get_settings().checksum_inline_max_bytes:
        return None
    digest, hashed = storage.sha256_object(key, bucket, version)
    if hashed != size_bytes:
        raise Conflict("The stored object changed while it was being verified", code="object_changed")
    return digest


def mismatch(declared: str | None, actual: str | None) -> bool:
    return bool(declared and actual and declared.lower() != actual.lower())
