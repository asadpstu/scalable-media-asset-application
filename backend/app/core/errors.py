"""Domain error taxonomy mapped to stable HTTP problem types.

Services raise these; the API layer converts them to RFC 9457 problem details
with a machine-readable ``code``. ``retryable`` distinguishes temporary
unavailability from permanent failures for clients and for worker retry logic.
"""
from __future__ import annotations

from typing import Any


class AppError(Exception):
    status_code = 500
    code = "internal_error"
    title = "Internal error"
    retryable = False

    def __init__(
        self,
        detail: str | None = None,
        *,
        code: str | None = None,
        headers: dict[str, str] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(detail or self.title)
        self.detail = detail or self.title
        if code:
            self.code = code
        self.headers = headers or {}
        self.extra = extra or {}


class ValidationFailed(AppError):
    status_code, code, title = 422, "validation_failed", "Validation failed"


class Unauthorized(AppError):
    status_code, code, title = 401, "unauthorized", "Unauthorized"


class Forbidden(AppError):
    status_code, code, title = 403, "forbidden", "Forbidden"


class NotFound(AppError):
    status_code, code, title = 404, "not_found", "Not found"


class Conflict(AppError):
    status_code, code, title = 409, "conflict", "Conflict"


class PreconditionFailed(AppError):
    status_code, code, title = 412, "precondition_failed", "Precondition failed"


class PayloadTooLarge(AppError):
    status_code, code, title = 413, "payload_too_large", "Payload too large"


class RangeNotSatisfiable(AppError):
    status_code, code, title = 416, "range_not_satisfiable", "Range not satisfiable"


class QuotaExceeded(AppError):
    status_code, code, title = 429, "quota_exceeded", "Tenant quota exceeded"
    retryable = True


class RateLimited(AppError):
    status_code, code, title = 429, "rate_limited", "Too many requests"
    retryable = True


class TenantThrottled(AppError):
    status_code, code, title = 429, "tenant_throttled", "Tenant is throttled"
    retryable = True


class ServiceUnavailable(AppError):
    """A dependency is temporarily unavailable; the request may be retried."""

    status_code, code, title = 503, "service_unavailable", "Service temporarily unavailable"
    retryable = True


class DependencyUnavailable(ServiceUnavailable):
    code = "dependency_unavailable"


class Overloaded(ServiceUnavailable):
    code = "overloaded"
    title = "Server overloaded"


# --- worker-side classification --------------------------------------------
class TransientProcessingError(RuntimeError):
    """Retry with backoff: network, throttling, broker or database blips."""


class PermanentProcessingError(RuntimeError):
    """Never retry: corrupt media, unsupported codec, policy or quota rejection."""


class ProcessingCancelled(RuntimeError):
    """Cooperative cancellation or enforcement termination was observed."""
