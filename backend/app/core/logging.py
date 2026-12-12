"""Structured JSON logging with correlation fields and secret redaction."""
from __future__ import annotations

import atexit
import copy
import json
import logging
import logging.handlers
import queue
import re
import sys
from datetime import datetime, timezone
from typing import Any

from .config import get_settings
from .context import current_context

_REDACTIONS = [
    # Presigned URL signatures and credentials.
    (re.compile(r"(X-Amz-(?:Signature|Credential|Security-Token)=)[^&\s\"']+", re.I), r"\1[REDACTED]"),
    (re.compile(r"(Bearer\s+)[A-Za-z0-9\-_.=]+", re.I), r"\1[REDACTED]"),
    (re.compile(r"(\"?(?:password|secret|token|authorization)\"?\s*[:=]\s*\"?)[^\",\s]+", re.I), r"\1[REDACTED]"),
]
_RESERVED = set(vars(logging.makeLogRecord({})).keys()) | {"message", "asctime"}
# One log line can never cost more than this much memory or log volume: messages,
# tracebacks and string extras are cut (head and tail kept) before redaction.
MAX_FIELD_CHARS = 16 * 1024


def clip(value: str, limit: int = MAX_FIELD_CHARS) -> str:
    if len(value) <= limit:
        return value
    keep = limit // 2
    return f"{value[:keep]}…[{len(value) - 2 * keep} chars truncated]…{value[-keep:]}"


def redact(value: str) -> str:
    for pattern, replacement in _REDACTIONS:
        value = pattern.sub(replacement, value)
    return value


class JsonFormatter(logging.Formatter):
    def __init__(self, service: str, environment: str) -> None:
        super().__init__()
        self.service = service
        self.environment = environment

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "service": self.service,
            "environment": self.environment,
            "logger": record.name,
            "message": redact(clip(record.getMessage())),
            # captured by _ContextQueueHandler on the calling thread, else read now
            **(getattr(record, "_correlation", None) or correlation_fields()),
        }
        for key, value in record.__dict__.items():
            if key not in _RESERVED and not key.startswith("_"):
                payload[key] = redact(clip(value)) if isinstance(value, str) else value
        if record.exc_info:
            payload["exception"] = redact(clip(self.formatException(record.exc_info), 4 * MAX_FIELD_CHARS))
        elif record.exc_text:
            payload["exception"] = redact(clip(record.exc_text, 4 * MAX_FIELD_CHARS))
        return json.dumps(payload, default=str, separators=(",", ":"))


def correlation_fields() -> dict[str, Any]:
    """Request context plus the active trace, read on the thread that logs."""
    fields: dict[str, Any] = dict(current_context())
    try:  # trace correlation when OpenTelemetry is active
        from opentelemetry import trace

        span_context = trace.get_current_span().get_span_context()
        if span_context.is_valid:
            fields["trace_id"] = f"{span_context.trace_id:032x}"
            fields["span_id"] = f"{span_context.span_id:016x}"
    except Exception:  # pragma: no cover - tracing is optional
        pass
    return fields


class _ContextQueueHandler(logging.handlers.QueueHandler):
    """Hands records to a background writer so request threads never block on stdout.

    Context variables (request id, tenant, trace) live on the calling thread, so
    they are captured here; message arguments and tracebacks are rendered now,
    while the objects they refer to are still current.
    """

    def prepare(self, record: logging.LogRecord) -> logging.LogRecord:
        record = copy.copy(record)
        record.msg = clip(record.getMessage())
        record.args = None
        if record.exc_info:
            record.exc_text = clip(logging.Formatter().formatException(record.exc_info), 4 * MAX_FIELD_CHARS)
            record.exc_info = None
        record._correlation = correlation_fields()
        return record


_listener: logging.handlers.QueueListener | None = None
_LOG_QUEUE_SIZE = 10_000  # bounded: if stdout stalls for long, drop rather than grow without limit


class _DroppingQueue(queue.Queue):
    def put_nowait(self, item: Any) -> None:
        try:
            super().put_nowait(item)
        except queue.Full:
            pass  # losing a log line is better than stalling a request


def _start_listener(handler: logging.Handler) -> logging.Handler:
    global _listener
    if _listener is not None:
        _listener.stop()
    log_queue: queue.Queue[Any] = _DroppingQueue(maxsize=_LOG_QUEUE_SIZE)
    _listener = logging.handlers.QueueListener(log_queue, handler, respect_handler_level=True)
    _listener.start()
    return _ContextQueueHandler(log_queue)


@atexit.register
def _flush_logs() -> None:
    if _listener is not None:
        _listener.stop()  # drains what is queued


def configure_logging(service: str | None = None) -> None:
    settings = get_settings()
    handler = logging.StreamHandler(sys.stdout)
    if settings.log_json:
        handler.setFormatter(JsonFormatter(service or settings.service_name, settings.environment))
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root = logging.getLogger()
    root.handlers[:] = [_start_listener(handler) if settings.log_async else handler]
    root.setLevel(settings.log_level.upper())
    # Library noise: access logs are produced by our own middleware.
    for noisy in ("uvicorn.access", "botocore", "urllib3", "opensearch", "celery.redirected"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
