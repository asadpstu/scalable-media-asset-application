"""Request correlation and Prometheus instrumentation."""
from __future__ import annotations

import time
import uuid
from contextlib import contextmanager
from typing import Iterator

from fastapi import Request, Response
from prometheus_client import Counter, Gauge, Histogram

HTTP_REQUESTS = Counter(
    "media_server_http_requests_total",
    "Total HTTP requests",
    ["method", "route", "status"],
)
HTTP_LATENCY = Histogram(
    "media_server_http_request_duration_seconds",
    "HTTP request duration in seconds",
    ["method", "route"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
)
STORAGE_OPERATIONS = Counter(
    "media_server_storage_operations_total",
    "S3-compatible storage operations",
    ["operation", "result"],
)
STORAGE_LATENCY = Histogram(
    "media_server_storage_operation_duration_seconds",
    "Storage operation duration",
    ["operation"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 15, 60),
)
SEARCH_OPERATIONS = Counter(
    "media_server_search_operations_total",
    "Search requests by backend and result",
    ["backend", "result"],
)
SEARCH_LATENCY = Histogram(
    "media_server_search_duration_seconds",
    "Search request duration",
    ["backend"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5),
)
PIPELINE_EXECUTIONS = Counter(
    "media_server_pipeline_executions_total",
    "Pipeline terminal state transitions",
    ["pipeline_type", "status"],
)
PIPELINE_STAGE_LATENCY = Histogram(
    "media_server_pipeline_stage_duration_seconds",
    "Pipeline stage duration",
    ["stage", "status"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 15, 30, 60, 300),
)
PIPELINE_ACTIVE = Gauge(
    "media_server_pipeline_active",
    "Current active pipeline executions observed by workers",
)
UPLOAD_BYTES = Counter(
    "media_server_upload_bytes_total",
    "Bytes finalized through multipart upload",
    ["asset_type"],
)

FRAME_ASSETS_CREATED = Counter(
    "media_server_frame_assets_created_total",
    "Extracted frame assets created by policy",
    ["mode"],
)
FRAME_EXTRACTION_REJECTIONS = Counter(
    "media_server_frame_extraction_rejections_total",
    "Frame extraction jobs rejected before decoding",
    ["reason"],
)
OUTBOX_PENDING_EVENTS = Gauge(
    "media_server_outbox_pending_events",
    "Committed integration events waiting for dispatch",
)
OUTBOX_OLDEST_AGE_SECONDS = Gauge(
    "media_server_outbox_oldest_age_seconds",
    "Age in seconds of the oldest unpublished outbox event",
)
PIPELINE_QUEUED = Gauge(
    "media_server_pipeline_queued",
    "Pipeline executions waiting or retrying for worker capacity",
)

CACHE_OPERATIONS = Counter(
    "media_server_cache_operations_total",
    "Redis cache lookups and writes",
    ["operation", "result"],
)
DELIVERY_DECISIONS = Counter(
    "media_server_delivery_decisions_total",
    "Selected asset delivery modes",
    ["mode", "asset_type"],
)
DEPENDENCY_HEALTH = Gauge(
    "media_server_dependency_healthy",
    "Last observed dependency health (1 healthy, 0 degraded)",
    ["dependency"],
)
DB_POOL_CHECKED_OUT = Gauge(
    "media_server_db_pool_checked_out",
    "Currently checked-out SQLAlchemy connections",
)
DB_POOL_CAPACITY = Gauge(
    "media_server_db_pool_capacity",
    "Configured SQLAlchemy pool plus overflow capacity per process",
)

RATE_LIMIT_REJECTIONS = Counter(
    "media_server_rate_limit_rejections_total",
    "Requests rejected by tenant quota",
    ["tenant_id"],
)


@contextmanager
def observe_storage_operation(operation: str) -> Iterator[None]:
    """Measure one storage operation and classify success or failure."""
    started = time.perf_counter()
    try:
        yield
    except Exception:
        STORAGE_OPERATIONS.labels(operation, "error").inc()
        raise
    else:
        STORAGE_OPERATIONS.labels(operation, "success").inc()
    finally:
        STORAGE_LATENCY.labels(operation).observe(time.perf_counter() - started)


@contextmanager
def observe_search(backend: str) -> Iterator[None]:
    """Measure one search request."""
    started = time.perf_counter()
    try:
        yield
    except Exception:
        SEARCH_OPERATIONS.labels(backend, "error").inc()
        raise
    else:
        SEARCH_OPERATIONS.labels(backend, "success").inc()
    finally:
        SEARCH_LATENCY.labels(backend).observe(time.perf_counter() - started)


async def instrument_request(request: Request, call_next) -> Response:
    """Attach a correlation ID and record low-cardinality HTTP metrics."""
    request_id = request.headers.get("X-Request-ID") or str(uuid.uuid4())
    request.state.request_id = request_id
    started = time.perf_counter()
    try:
        response: Response = await call_next(request)
    except Exception:
        route = request.scope.get("route")
        route_path = getattr(route, "path", request.url.path)
        HTTP_REQUESTS.labels(request.method, route_path, "500").inc()
        HTTP_LATENCY.labels(request.method, route_path).observe(
            time.perf_counter() - started
        )
        raise
    route = request.scope.get("route")
    route_path = getattr(route, "path", request.url.path)
    elapsed = time.perf_counter() - started
    HTTP_REQUESTS.labels(request.method, route_path, str(response.status_code)).inc()
    HTTP_LATENCY.labels(request.method, route_path).observe(elapsed)
    response.headers["X-Request-ID"] = request_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    return response
