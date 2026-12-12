"""ASGI application factory.

Layering: ``api`` (HTTP) → ``services`` (use cases, transactions) →
``infra`` (S3, Redis, OpenSearch) / ``db`` + ``models`` (PostgreSQL).
Workers reuse ``services`` and ``processing``; nothing imports ``api``.
"""
from __future__ import annotations

from fastapi import FastAPI, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from app.api.errors import install as install_error_handlers
from app.api.middleware import RequestContextMiddleware
from app.api.routes import api_router, health_router
from app.core.config import get_settings
from app.core.logging import configure_logging
from app.core.metrics import metrics_registry
from app.core.tracing import configure_tracing
from app.db import session as db_session

OPENAPI_TAGS = [
    {"name": "Authentication", "description": "First-run setup and tenant-scoped bearer tokens."},
    {"name": "Assets", "description": "Register, search, update, preview and deliver media assets."},
    {"name": "Uploads", "description": "Resumable direct-to-S3 multipart uploads (up to 10 GB)."},
    {"name": "Lineage", "description": "Record transformations and traverse ancestors/descendants."},
    {"name": "Pipelines", "description": "Asynchronous FFmpeg/Pillow processing with live SSE progress."},
    {"name": "Tenancy", "description": "Quota usage and noisy-neighbour enforcement state."},
    {"name": "Administration", "description": "Workspaces, budgets and scoped tenant enforcement."},
    {"name": "Operations", "description": "Health, readiness, system status and metrics."},
]


def create_app() -> FastAPI:
    settings = get_settings()
    settings.validate_for_runtime()
    configure_logging()
    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        summary="Multi-tenant media catalog with lineage, direct S3 delivery and asynchronous processing",
        description=(
            "Create the first workspace with **POST /api/v1/auth/setup**, then authenticate with "
            "**POST /api/v1/auth/login**. Every resource API is tenant scoped. Errors use RFC 9457 problem "
            "details with a stable `code`. Unsafe POSTs accept an `Idempotency-Key` header."
        ),
        openapi_tags=OPENAPI_TAGS,
    )
    install_error_handlers(app)
    app.include_router(health_router)
    app.include_router(api_router, prefix=settings.api_prefix)
    # A plain route (not the exporter's ASGI sub-app): no /metrics -> /metrics/
    # redirect, and compression is left to GZipMiddleware alone (the sub-app's
    # own gzip plus the middleware produced an unparseable double-encoded body).
    @app.get("/metrics", include_in_schema=False)
    def metrics() -> Response:
        return Response(generate_latest(metrics_registry()), media_type=CONTENT_TYPE_LATEST)

    app.add_middleware(GZipMiddleware, minimum_size=2048)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key", "X-Request-ID", "Range", "Last-Event-ID"],
        expose_headers=["X-Request-ID", "ETag", "Content-Range", "Accept-Ranges", "Retry-After", "Location"],
        max_age=600,
    )
    app.add_middleware(RequestContextMiddleware)
    configure_tracing(settings.service_name, fastapi_app=app, engine=db_session.engine)
    return app


app = create_app()
