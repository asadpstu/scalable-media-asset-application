"""Prometheus metric definitions (one registry, bounded label sets).

Label rules: ``route`` is the matched route template (``unmatched`` otherwise),
``tenant`` labels are only used on low-rate enforcement counters, never on
per-request histograms, to keep series count bounded.
"""
from __future__ import annotations

import os
import time
from collections.abc import Iterator
from contextlib import contextmanager

from prometheus_client import REGISTRY, CollectorRegistry, Counter, Gauge, Histogram, multiprocess


def metrics_registry() -> CollectorRegistry:
    """Registry to expose: aggregated across processes when PROMETHEUS_MULTIPROC_DIR is set.

    Uvicorn with several workers and Celery's prefork pool both run more than one
    process per container; each writes its samples to that directory.
    """
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
        return registry
    return REGISTRY


LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10)

# --- HTTP ------------------------------------------------------------------------
HTTP_REQUESTS = Counter("media_server_http_requests_total", "HTTP requests", ["method", "route", "status"])
HTTP_LATENCY = Histogram(
    "media_server_http_request_duration_seconds", "HTTP request latency", ["method", "route"], buckets=LATENCY_BUCKETS
)
HTTP_INFLIGHT = Gauge("media_server_http_inflight_requests", "In-flight HTTP requests on this replica", multiprocess_mode="livesum")
HTTP_SHED = Counter("media_server_http_load_shed_total", "Requests rejected by replica concurrency limiter")

# --- database -----------------------------------------------------------------------
DB_QUERY_LATENCY = Histogram(
    "media_server_db_query_duration_seconds", "SQL statement latency", ["operation"], buckets=LATENCY_BUCKETS
)
DB_SLOW_QUERIES = Counter("media_server_db_slow_queries_total", "Statements slower than 500ms", ["operation"])
DB_POOL_CHECKED_OUT = Gauge("media_server_db_pool_checked_out", "Checked-out connections", multiprocess_mode="livesum")
DB_POOL_CAPACITY = Gauge("media_server_db_pool_capacity", "Pool size + overflow", multiprocess_mode="livemax")
DB_TRANSACTION_FAILURES = Counter("media_server_db_transaction_failures_total", "Rolled back transactions", ["reason"])

# --- cache -----------------------------------------------------------------------------
CACHE_OPERATIONS = Counter("media_server_cache_operations_total", "Cache operations", ["cache", "result"])
CACHE_LATENCY = Histogram("media_server_cache_operation_duration_seconds", "Redis command latency", ["operation"], buckets=LATENCY_BUCKETS)

# --- storage ----------------------------------------------------------------------------
STORAGE_OPERATIONS = Counter("media_server_storage_operations_total", "S3 operations", ["operation", "result"])
STORAGE_LATENCY = Histogram(
    "media_server_storage_operation_duration_seconds", "S3 latency", ["operation"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 15, 60),
)
STORAGE_BREAKER_STATE = Gauge("media_server_storage_circuit_open", "1 when the S3 circuit breaker is open", multiprocess_mode="max")
UPLOAD_BYTES = Counter("media_server_upload_bytes_total", "Bytes finalized via multipart upload", ["asset_type"])
UPLOAD_FAILURES = Counter("media_server_upload_failures_total", "Upload failures", ["reason"])
DELIVERY_DECISIONS = Counter("media_server_delivery_decisions_total", "Delivery mode decisions", ["mode"])

# --- search --------------------------------------------------------------------------------
SEARCH_OPERATIONS = Counter("media_server_search_operations_total", "Search requests", ["backend", "result"])
SEARCH_LATENCY = Histogram("media_server_search_duration_seconds", "Search latency", ["backend"], buckets=LATENCY_BUCKETS)

# --- lineage --------------------------------------------------------------------------------
LINEAGE_QUERY_LATENCY = Histogram(
    "media_server_lineage_query_duration_seconds", "Lineage traversal latency", ["direction"], buckets=LATENCY_BUCKETS
)
LINEAGE_REGISTRATIONS = Counter("media_server_lineage_registrations_total", "Transformation registrations", ["result"])

# --- workers / pipelines -----------------------------------------------------------------
PIPELINE_EXECUTIONS = Counter("media_server_pipeline_executions_total", "Pipeline terminal states", ["pipeline_type", "status"])
PIPELINE_STAGE_LATENCY = Histogram(
    "media_server_pipeline_stage_duration_seconds", "Pipeline stage duration", ["stage", "status"],
    buckets=(0.1, 0.5, 1, 2.5, 5, 15, 30, 60, 300, 900, 3600),
)
PIPELINE_ACTIVE = Gauge("media_server_pipeline_active", "Executions running in this worker", multiprocess_mode="livesum")
PIPELINE_RETRIES = Counter("media_server_pipeline_retries_total", "Task retries", ["reason"])
PIPELINE_DEAD_LETTERED = Counter("media_server_pipeline_dead_lettered_total", "Executions moved to dead letter", ["reason"])
FRAME_ASSETS_CREATED = Counter("media_server_frame_assets_created_total", "Frame assets created", ["mode"])
FRAME_EXTRACTION_REJECTIONS = Counter("media_server_frame_extraction_rejections_total", "Rejected frame jobs", ["reason"])
REAPER_REQUEUED = Counter("media_server_reaper_requeued_total", "Stale executions requeued by the reaper")
UPLOADS_EXPIRED = Counter("media_server_uploads_expired_total", "Expired multipart sessions aborted")

# --- queue / outbox (set by the background collector) -------------------------------------
QUEUE_DEPTH = Gauge("media_server_queue_depth", "Broker queue depth", ["queue"], multiprocess_mode="max")
OUTBOX_PENDING = Gauge("media_server_outbox_pending_events", "Unpublished outbox events", multiprocess_mode="max")
OUTBOX_OLDEST_AGE = Gauge("media_server_outbox_oldest_age_seconds", "Oldest unpublished outbox event age", multiprocess_mode="max")
OUTBOX_DEAD = Gauge("media_server_outbox_dead_events", "Outbox events that exhausted retries", multiprocess_mode="max")
PIPELINES_BY_STATUS = Gauge("media_server_pipelines", "Pipeline executions by status", ["status"], multiprocess_mode="max")
DEPENDENCY_HEALTH = Gauge("media_server_dependency_healthy", "Dependency health (1/0)", ["dependency"], multiprocess_mode="min")

# --- tenancy (bounded: only emitted on rejections / enforcement) ---------------------------
TENANT_REJECTIONS = Counter("media_server_tenant_rejections_total", "Admission rejections", ["tenant", "reason"])
TENANT_ENFORCEMENT_ACTIONS = Counter("media_server_tenant_enforcement_actions_total", "Enforcement actions", ["action"])
TENANTS_THROTTLED = Gauge("media_server_tenants_throttled", "Tenants currently throttled or suspended", multiprocess_mode="max")
TENANT_JOB_SLOTS_IN_USE = Gauge("media_server_tenant_job_slots_in_use", "Worker slots in use across tenants", multiprocess_mode="max")


@contextmanager
def observe(histogram: Histogram, counter: Counter | None, *labels: str) -> Iterator[None]:
    """Time a block and count success/error with the same leading labels."""
    started = time.perf_counter()
    try:
        yield
    except Exception:
        if counter is not None:
            counter.labels(*labels, "error").inc()
        raise
    else:
        if counter is not None:
            counter.labels(*labels, "success").inc()
    finally:
        histogram.labels(*labels).observe(time.perf_counter() - started)

RATE_LIMIT_DEGRADED = Counter(
    "media_rate_limit_degraded_total",
    "Admission decisions made locally because the shared limiter (Redis) was unavailable",
    ["check"],
)

SLOT_ADMISSIONS = Counter(
    "media_server_worker_slot_admissions_total",
    "Worker admission decisions by path: redis (normal), degraded (PostgreSQL locks while Redis is down), deferred",
    ["path"],
)
