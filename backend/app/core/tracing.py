"""OpenTelemetry setup: API → PostgreSQL → Redis → S3 → Celery → worker.

Tracing is opt-in (``OTEL_ENABLED=true``) so tests and minimal deployments do
not need a collector. Trace context crosses the queue through Celery task
headers (the Celery instrumentation propagates it automatically).
"""
from __future__ import annotations

import logging

from .config import get_settings

logger = logging.getLogger(__name__)
_configured = False


def configure_tracing(service_name: str, *, fastapi_app=None, engine=None) -> None:
    global _configured
    settings = get_settings()
    if not settings.otel_enabled:
        return
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        from opentelemetry.instrumentation.botocore import BotocoreInstrumentor
        from opentelemetry.instrumentation.redis import RedisInstrumentor
        from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor
        from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
    except ImportError:  # pragma: no cover
        logger.warning("opentelemetry packages missing; tracing disabled")
        return

    if not _configured:
        provider = TracerProvider(
            resource=Resource.create(
                {
                    "service.name": service_name,
                    "service.version": settings.app_version,
                    "deployment.environment": settings.environment,
                }
            ),
            sampler=ParentBased(TraceIdRatioBased(settings.otel_sample_ratio)),
        )
        provider.add_span_processor(
            BatchSpanProcessor(OTLPSpanExporter(endpoint=f"{settings.otel_exporter_otlp_endpoint}/v1/traces"))
        )
        trace.set_tracer_provider(provider)
        RedisInstrumentor().instrument()
        BotocoreInstrumentor().instrument()
        _configured = True

    if engine is not None:
        SQLAlchemyInstrumentor().instrument(engine=engine)
    if fastapi_app is not None:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        FastAPIInstrumentor.instrument_app(fastapi_app, excluded_urls="health/.*,metrics")


def instrument_celery() -> None:
    if not get_settings().otel_enabled:
        return
    from opentelemetry.instrumentation.celery import CeleryInstrumentor

    CeleryInstrumentor().instrument()
