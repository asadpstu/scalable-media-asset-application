"""Celery application: broker on a dedicated non-evicting Redis.

Reliability settings:
* ``acks_late`` + ``reject_on_worker_lost``: a task is redelivered if a worker dies.
* ``visibility_timeout`` exceeds the longest task time limit, so Redis never
  redelivers a task that is still legitimately running (duplicate execution).
* ``prefetch_multiplier=1``: long media tasks are not hoarded by one worker.
* No result backend: state lives in PostgreSQL, not in Redis.
"""
from __future__ import annotations

from celery import Celery
from kombu import Queue

from app.core.config import get_settings
from app.core.tracing import instrument_celery
from app.workers.queues import WORKER_QUEUES

settings = get_settings()

celery_app = Celery("media-worker", broker=settings.broker_url)
celery_app.conf.update(
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    broker_transport_options={
        "visibility_timeout": settings.broker_visibility_timeout_seconds,
        "socket_timeout": 5,
        "socket_connect_timeout": 5,
    },
    task_ignore_result=True,
    task_queues=[Queue(name) for name in WORKER_QUEUES],
    task_default_queue="media",
    task_routes={"media.process_pipeline": {"queue": "media"}},
    task_soft_time_limit=settings.task_soft_time_limit_seconds,
    task_time_limit=settings.task_soft_time_limit_seconds + 300,
    worker_max_tasks_per_child=200,
    # A child whose resident memory exceeds this after a task is replaced by a fresh one,
    # so a leak or one oversized task cannot grow until the kernel OOM-kills it mid-job.
    worker_max_memory_per_child=settings.worker_max_memory_per_child_mb * 1024,  # KiB
    worker_send_task_events=True,
    task_send_sent_event=True,
)
instrument_celery()
