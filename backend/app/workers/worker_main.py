"""Celery worker entrypoint: ``celery -A app.workers.worker_main worker``.

Importing the task module registers tasks; worker-side metrics are exposed on
``WORKER_METRICS_PORT`` when the worker process starts.
"""
from celery.signals import worker_process_init, worker_ready
from prometheus_client import start_http_server

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.core.metrics import metrics_registry

from . import tasks  # noqa: F401  (register tasks)
from .celery_app import celery_app

app = celery_app


@worker_ready.connect
def _on_ready(**_kwargs) -> None:
    """Expose metrics aggregated across prefork children (PROMETHEUS_MULTIPROC_DIR)."""
    start_http_server(get_settings().worker_metrics_port, registry=metrics_registry())


@worker_process_init.connect
def _on_child(**_kwargs) -> None:
    configure_logging("media-worker")
