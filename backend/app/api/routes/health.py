"""Liveness/readiness probes.

* ``/health/live`` — process is up (no dependency checks; never restarts pods
  because a dependency is down).
* ``/health/ready`` — PostgreSQL reachable within a short timeout. Redis, S3 and
  OpenSearch failures degrade features but keep the replica in rotation, so a
  partial outage does not become a total one.
"""
from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter
from sqlalchemy import text

from app.core.config import get_settings
from app.core.errors import ServiceUnavailable
from app.core.metrics import DEPENDENCY_HEALTH
from app.db.session import SessionLocal
from app.infra.cache import get_cache
from app.infra.search import get_search
from app.infra.storage import get_storage

router = APIRouter(tags=["Operations"])


@router.get("/health/live", summary="Process liveness probe")
def live() -> dict[str, str]:
    return {"status": "alive", "version": get_settings().app_version}


@router.get("/health/ready", summary="Dependency readiness probe")
def ready() -> dict[str, Any]:
    components: dict[str, dict[str, Any]] = {}

    def check(name: str, fn) -> None:
        started = time.perf_counter()
        try:
            healthy = bool(fn())
        except Exception:
            healthy = False
        components[name] = {"healthy": healthy, "latency_ms": round((time.perf_counter() - started) * 1000, 1)}
        DEPENDENCY_HEALTH.labels(name).set(1 if healthy else 0)

    def database() -> bool:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
        return True

    check("postgresql", database)
    check("redis_cache", get_cache().ping)
    check("object_storage", get_storage("api").ping)
    check("opensearch", get_search().ping)
    if not components["postgresql"]["healthy"]:
        raise ServiceUnavailable("PostgreSQL is unavailable", code="not_ready")
    degraded = [name for name, item in components.items() if not item["healthy"]]
    return {"status": "ready", "mode": "degraded" if degraded else "normal", "components": components,
            "degraded_capabilities": degraded}
