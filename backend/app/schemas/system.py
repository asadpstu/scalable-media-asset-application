"""Operational status schemas for the console's live dashboard."""
from __future__ import annotations

from pydantic import BaseModel


class DependencyStatus(BaseModel):
    name: str
    healthy: bool
    latency_ms: float | None = None
    detail: str | None = None


class SystemStatus(BaseModel):
    status: str
    version: str
    dependencies: list[DependencyStatus]
    outbox_pending: int
    outbox_oldest_age_seconds: float
    queue_depths: dict[str, int]
    pipelines_by_status: dict[str, int]
    tenants_throttled: int
