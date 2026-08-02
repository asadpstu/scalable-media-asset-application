"""Idempotent one-shot infrastructure initialization.

Fresh installations intentionally contain no seeded tenants, users, assets, or
pipelines. The first administrator creates a workspace through the setup API.
"""
from __future__ import annotations

import time

from sqlalchemy import select

from .db import SessionLocal
from .models import Asset
from .search import search_service
from .storage import storage


def _wait_for_dependencies() -> None:
    for attempt in range(1, 41):
        try:
            storage.client.head_bucket(Bucket=storage.bucket)
            search_service.ensure_index()
            return
        except Exception as exc:
            if attempt == 40:
                raise RuntimeError("Initialization dependencies did not become ready") from exc
            time.sleep(2)


def initialize() -> None:
    """Create projections and re-index any durable catalog records."""
    _wait_for_dependencies()
    with SessionLocal() as db:
        assets = list(db.scalars(select(Asset).where(Asset.status != "deleted")))
        if assets:
            search_service.bulk_index(assets, refresh=True)


if __name__ == "__main__":
    initialize()
