"""Exception handlers: every error is an RFC 9457 problem with a stable code."""
from __future__ import annotations

from collections.abc import Mapping

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeout
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.context import request_id_var
from app.core.errors import AppError
from app.core.logging import get_logger

logger = get_logger(__name__)
PROBLEM_BASE = "https://media-asset-server.dev/problems/"


def _problem(request: Request, status: int, title: str, detail: str, code: str, *, retryable: bool = False,
             errors: list | None = None, headers: Mapping[str, str] | None = None) -> JSONResponse:
    body = {
        "type": PROBLEM_BASE + code.replace("_", "-"),
        "title": title,
        "status": status,
        "detail": detail,
        "instance": request.url.path,
        "code": code,
        "retryable": retryable,
        "request_id": request_id_var.get(),
    }
    if errors:
        body["errors"] = errors
    return JSONResponse(body, status_code=status, headers=dict(headers or {}), media_type="application/problem+json")


def install(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def app_error(request: Request, exc: AppError) -> JSONResponse:
        if exc.status_code >= 500:
            logger.warning("request failed: %s", exc.detail, extra={"code": exc.code})
        return _problem(request, exc.status_code, exc.title, exc.detail, exc.code, retryable=exc.retryable,
                        headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = [
            {"loc": [str(part) for part in err.get("loc", ())], "msg": err.get("msg"), "type": err.get("type")}
            for err in exc.errors()
        ]
        detail = "; ".join(f"{'.'.join(e['loc'])}: {e['msg']}" for e in errors)[:2000]
        return _problem(request, 422, "Validation failed", detail, "validation_failed", errors=errors)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        return _problem(request, exc.status_code, str(exc.detail), str(exc.detail), code, headers=exc.headers)

    @app.exception_handler(PoolTimeout)
    async def pool_exhausted(request: Request, exc: PoolTimeout) -> JSONResponse:
        # Fail fast when the DB pool is saturated instead of queueing unboundedly.
        return _problem(request, 503, "Database pool exhausted", "Server is at database capacity; retry shortly",
                        "db_pool_exhausted", retryable=True, headers={"Retry-After": "1"})

    @app.exception_handler(OperationalError)
    async def db_unavailable(request: Request, exc: OperationalError) -> JSONResponse:
        logger.error("database operational error", exc_info=exc)
        return _problem(request, 503, "Database unavailable", "A database error occurred; retry shortly",
                        "db_unavailable", retryable=True, headers={"Retry-After": "2"})

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("unhandled error")
        return _problem(request, 500, "Internal error", "An unexpected error occurred", "internal_error")
