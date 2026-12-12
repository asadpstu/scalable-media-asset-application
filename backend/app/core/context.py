"""Request/job correlation context propagated through logs, metrics and traces."""
from __future__ import annotations

from contextvars import ContextVar
from typing import Any

request_id_var: ContextVar[str | None] = ContextVar("request_id", default=None)
tenant_id_var: ContextVar[str | None] = ContextVar("tenant_id", default=None)
user_id_var: ContextVar[str | None] = ContextVar("user_id", default=None)
job_id_var: ContextVar[str | None] = ContextVar("job_id", default=None)
execution_id_var: ContextVar[str | None] = ContextVar("execution_id", default=None)
asset_id_var: ContextVar[str | None] = ContextVar("asset_id", default=None)

_ALL = {
    "request_id": request_id_var,
    "tenant_id": tenant_id_var,
    "user_id": user_id_var,
    "job_id": job_id_var,
    "execution_id": execution_id_var,
    "asset_id": asset_id_var,
}


def current_context() -> dict[str, Any]:
    """Return non-empty correlation fields for structured logs."""
    return {name: var.get() for name, var in _ALL.items() if var.get() is not None}


def bind(**values: str | None) -> list[tuple[ContextVar, Any]]:
    """Bind context values and return tokens for :func:`unbind`."""
    tokens = []
    for name, value in values.items():
        var = _ALL[name]
        tokens.append((var, var.set(value)))
    return tokens


def unbind(tokens: list[tuple[ContextVar, Any]]) -> None:
    for var, token in reversed(tokens):
        var.reset(token)
