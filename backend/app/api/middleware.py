"""Pure-ASGI middleware: correlation, metrics, security headers, load shedding.

Implemented as raw ASGI (not ``BaseHTTPMiddleware``) so streaming responses
(SSE, Range proxy) are not buffered and per-request overhead stays minimal.
"""
from __future__ import annotations

import random
import re
import time
import uuid

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import get_settings
from app.core.context import request_id_var, tenant_id_var, user_id_var
from app.core.logging import get_logger
from app.core.metrics import HTTP_INFLIGHT, HTTP_LATENCY, HTTP_REQUESTS, HTTP_SHED

logger = get_logger("app.access")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{8,128}$")
SECURITY_HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"no-referrer"),
    (b"x-frame-options", b"DENY"),
    (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
    (b"cross-origin-resource-policy", b"same-origin"),
]
UNSHEDDABLE = ("/health/", "/metrics")


class RequestContextMiddleware:
    """Request IDs, access logs, RED metrics, security headers and a replica-level
    concurrency cap (sheds with 503 + Retry-After before the DB pool saturates)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        settings = get_settings()
        self.limit = settings.replica_max_concurrency
        self.sample_rate = settings.access_log_sample_rate
        self.slow_request_seconds = settings.slow_request_ms / 1000
        self.inflight = 0  # mutated only on the event loop thread (no await between check and update)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = scope.get("path", "")
        headers = dict(scope.get("headers") or [])
        incoming = headers.get(b"x-request-id", b"").decode("latin-1")
        request_id = incoming if _REQUEST_ID.match(incoming) else uuid.uuid4().hex
        tokens = [request_id_var.set(request_id), tenant_id_var.set(None), user_id_var.set(None)]
        try:
            await self._handle(scope, receive, send, path, request_id)
        finally:  # every path, including load shedding, restores the request context
            for var, token in zip((request_id_var, tenant_id_var, user_id_var), tokens):
                var.reset(token)

    async def _handle(self, scope: Scope, receive: Receive, send: Send, path: str, request_id: str) -> None:
        method = scope.get("method", "GET")
        sheddable = not path.startswith(UNSHEDDABLE) and not path.endswith("/stream")
        if sheddable:
            if self.inflight >= self.limit:
                HTTP_SHED.inc()
                HTTP_REQUESTS.labels(method, "shed", "503").inc()  # shed requests still count toward the error rate
                await self._reject(send, request_id)
                return
            self.inflight += 1
        started = time.perf_counter()
        status_holder = {"status": 500}
        HTTP_INFLIGHT.inc()

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                status_holder["status"] = message["status"]
                headers = list(message.get("headers", []))
                extra = [(b"x-request-id", request_id.encode())] + SECURITY_HEADERS
                # API answers are per-tenant: no shared cache may keep them unless the
                # route opted in (immutable renditions, SSE streams).
                if not any(name.lower() == b"cache-control" for name, _ in headers):
                    extra.append((b"cache-control", b"no-store"))
                message["headers"] = headers + extra
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            elapsed = time.perf_counter() - started
            route = scope.get("route")
            template = getattr(route, "path", None) or "unmatched"
            HTTP_REQUESTS.labels(method, template, str(status_holder["status"])).inc()
            if not template.endswith("/stream"):
                HTTP_LATENCY.labels(method, template).observe(elapsed)
            HTTP_INFLIGHT.dec()
            if sheddable:
                self.inflight -= 1
            if not path.startswith(UNSHEDDABLE) and self._should_log(status_holder["status"], elapsed):
                logger.info(
                    "request",
                    extra={"method": method, "route": template, "status": status_holder["status"],
                           "duration_ms": round(elapsed * 1000, 2),
                           "tenant": (scope.get("state") or {}).get("tenant_id")},
                )

    def _should_log(self, status: int, elapsed: float) -> bool:
        """Every failure and every slow request; successful fast ones at the sample rate.

        Counts and latency of all requests are in Prometheus; at thousands of
        requests per second a line per success costs more than it tells.
        """
        if status >= 400 or elapsed >= self.slow_request_seconds:
            return True
        return self.sample_rate >= 1.0 or random.random() < self.sample_rate

    @staticmethod
    async def _reject(send: Send, request_id: str) -> None:
        body = (
            b'{"type":"https://media-asset-server.dev/problems/overloaded","title":"Server overloaded",'
            b'"status":503,"detail":"Replica concurrency limit reached; retry with backoff",'
            b'"code":"overloaded","retryable":true}'
        )
        await send({
            "type": "http.response.start",
            "status": 503,
            "headers": [(b"content-type", b"application/problem+json"), (b"retry-after", b"1"),
                        (b"x-request-id", request_id.encode()), (b"content-length", str(len(body)).encode())],
        })
        await send({"type": "http.response.body", "body": body})
