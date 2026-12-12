"""Idempotency keys for unsafe POSTs (exactly-once *effects* under retries).

* A key is scoped to (tenant, operation) and bound to a fingerprint of the
  request body: replaying the same key with a different body → 422.
* The first request inserts an ``in_progress`` record inside its own business
  transaction; a concurrent duplicate hits the unique constraint → 409
  ``idempotency_in_progress`` (client retries later) instead of executing twice.
* The stored response is replayed for completed keys until ``expires_at``.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Conflict, ValidationFailed
from app.models import IdempotencyRecord, utc_now


def fingerprint(payload: Any) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()


@dataclass
class Replay:
    status_code: int
    body: dict[str, Any]


class IdempotencyGuard:
    def __init__(self, db: Session, tenant_id: str, operation: str, key: str | None, payload: Any) -> None:
        self.db = db
        self.tenant_id = tenant_id
        self.operation = operation
        self.key = key
        self.fingerprint = fingerprint(payload) if key else ""
        self.record: IdempotencyRecord | None = None

    def begin(self) -> Replay | None:
        """Return a stored replay, or reserve the key in the current transaction."""
        if not self.key:
            return None
        existing = self.db.scalar(
            select(IdempotencyRecord).where(
                IdempotencyRecord.tenant_id == self.tenant_id,
                IdempotencyRecord.operation == self.operation,
                IdempotencyRecord.idempotency_key == self.key,
            )
        )
        if existing is not None:
            if existing.request_fingerprint and existing.request_fingerprint != self.fingerprint:
                raise ValidationFailed(
                    "Idempotency-Key was already used with a different request body", code="idempotency_key_reused"
                )
            if existing.state == "completed":
                return Replay(existing.response_status, existing.response_body)
            raise Conflict("A request with this Idempotency-Key is still in progress", code="idempotency_in_progress")
        self.record = IdempotencyRecord(
            tenant_id=self.tenant_id,
            operation=self.operation,
            idempotency_key=self.key,
            request_fingerprint=self.fingerprint,
            state="in_progress",
            expires_at=utc_now() + timedelta(hours=get_settings().idempotency_ttl_hours),
        )
        self.db.add(self.record)
        try:
            self.db.flush()
        except IntegrityError as exc:
            self.db.rollback()
            raise Conflict("A request with this Idempotency-Key is still in progress", code="idempotency_in_progress") from exc
        return None

    def complete(self, status_code: int, body: dict[str, Any]) -> None:
        """Store the response in the same transaction as the business effect."""
        if self.record is not None:
            self.record.state = "completed"
            self.record.response_status = status_code
            self.record.response_body = body
