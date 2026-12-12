"""Worker queue names and depth inspection, shared by routing, the status API and metrics."""
from __future__ import annotations

from typing import cast

from app.infra.cache import make_redis

MEDIA_QUEUE = "media"
LARGE_MEDIA_QUEUE = "media-large"  # full transcodes / dense frame jobs, isolated from short work
WORKER_QUEUES: tuple[str, ...] = (MEDIA_QUEUE, LARGE_MEDIA_QUEUE)


def queue_depths(broker_url: str) -> dict[str, int]:
    """Messages waiting per queue (Celery's Redis transport keeps each queue as a list)."""
    broker = make_redis(broker_url)
    return {queue: int(cast(int, broker.llen(queue))) for queue in WORKER_QUEUES}
