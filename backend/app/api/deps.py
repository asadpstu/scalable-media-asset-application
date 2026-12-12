"""FastAPI dependencies: database session, authentication and admission control."""
from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from typing import Annotated

import anyio
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.core.context import tenant_id_var, user_id_var
from app.core.errors import RateLimited, TenantThrottled, Unauthorized
from app.core.metrics import TENANT_REJECTIONS
from app.core.security import decode_access_token
from app.db.session import SessionLocal
from app.infra.cache import get_cache
from app.infra.ratelimit import get_rate_limiter
from app.models.tenancy import EnforcementState
from app.services import auth, sessions, tenancy
from app.services.auth import Principal

_bearer = HTTPBearer(auto_error=False)


async def _database() -> AsyncIterator[Session]:
    """One session per request, created and (when unused) closed without a thread hop.

    A session opens no connection until first used. Only a session that holds one
    is closed in a worker thread, because returning it rolls back (database I/O).
    The close is shielded so a client disconnect cannot leak a pooled connection.
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        if db.in_transaction():
            with anyio.CancelScope(shield=True):
                await run_in_threadpool(db.close)
        else:
            db.close()


Database = Annotated[Session, Depends(_database)]


def _limits(db: Session, tenant_id: str) -> dict:
    """Tenant admission limits, cached briefly (one DB read per 5 s per replica)."""

    def load() -> dict:
        quota = tenancy.ensure_quota(db, tenant_id)
        state = tenancy.enforcement_state(db, tenant_id).state
        db.commit()
        return {
            "rps": quota.requests_per_second,
            "burst": quota.burst,
            "inflight": quota.max_inflight_requests,
            "state": state,
        }

    return get_cache().get_or_load(f"limits:{tenant_id}", load, ttl=5, local=True)


def _record_violation(tenant_id: str, reason: str) -> None:
    TENANT_REJECTIONS.labels(tenant_id, reason).inc()
    violations = get_rate_limiter().record_violation(tenant_id)
    if violations and violations % 10 == 0:  # evaluate policy periodically, not per request
        with SessionLocal() as db:
            if tenancy.evaluate_violations(db, tenant_id, violations):
                db.commit()
                get_cache().delete(f"limits:{tenant_id}")


async def current_principal(
    request: Request,
    db: Database,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> AsyncIterator[Principal]:
    """Authenticate, then admit the request under the tenant's budgets.

    Order: JWT → principal (cached) → enforcement state → token bucket →
    in-flight cap. The in-flight slot is released when the request finishes.
    Runs on the event loop: the warm path is CPU plus one async Redis call, and
    only cache misses (principal, limits) go to a worker thread for their I/O.
    """
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise Unauthorized("Bearer token required", code="missing_token", headers={"WWW-Authenticate": "Bearer"})
    claims = decode_access_token(credentials.credentials)  # verified once per token per process
    principal = auth.cached_principal(credentials.credentials)
    if principal is None:
        principal = await run_in_threadpool(auth.resolve_principal, db, credentials.credentials)
    tenant_id_var.set(principal.tenant_id)
    user_id_var.set(principal.user_id)
    request.state.tenant_id = principal.tenant_id

    cached_limits = get_cache().local.get(f"limits:{principal.tenant_id}")
    limits: dict = cached_limits if cached_limits is not None else await run_in_threadpool(_limits, db, principal.tenant_id)
    if limits["state"] == EnforcementState.SUSPENDED.value and not principal.is_platform_admin:
        TENANT_REJECTIONS.labels(principal.tenant_id, "suspended").inc()
        raise TenantThrottled("Tenant is suspended by the enforcement policy", code="tenant_suspended",
                              headers={"Retry-After": "60"})
    rps, burst = limits["rps"], limits["burst"]
    if limits["state"] == EnforcementState.THROTTLED.value:
        rps, burst = max(1, rps // 2), max(1, burst // 2)
    limiter = get_rate_limiter()
    lease = uuid.uuid4().hex
    decision = await limiter.admit_async(principal.tenant_id, principal.user_id, rps, burst, lease, limits["inflight"],
                                         claims.session_id, claims.token_version)
    if decision.allowed and decision.degraded and await run_in_threadpool(
            sessions.is_revoked_in_db, db, claims.user_id, claims.session_id, claims.token_version):
        # Redis could not answer the revocation check: PostgreSQL is authoritative.
        await limiter.release_inflight_async(principal.tenant_id, lease)
        raise Unauthorized("Token has been revoked", code="token_revoked", headers={"WWW-Authenticate": "Bearer"})
    if decision.reason == "revoked":
        raise Unauthorized("Token has been revoked", code="token_revoked", headers={"WWW-Authenticate": "Bearer"})
    if not decision.allowed:
        await run_in_threadpool(_record_violation, principal.tenant_id, decision.reason)
        if decision.reason == "inflight":
            raise RateLimited("Too many concurrent requests for this tenant", code="inflight_limited",
                              headers={"Retry-After": "1"})
        raise RateLimited(
            "Tenant request rate exceeded", code="rate_limited",
            headers={"Retry-After": str(max(1, int(decision.retry_after_seconds + 0.999)))},
        )
    try:
        yield principal
    finally:
        with anyio.CancelScope(shield=True):
            await limiter.release_inflight_async(principal.tenant_id, lease)


CurrentPrincipal = Annotated[Principal, Depends(current_principal)]


def platform_admin(principal: CurrentPrincipal) -> Principal:
    return auth.require_platform_admin(principal)


PlatformAdmin = Annotated[Principal, Depends(platform_admin)]


def streaming_principal(
    request: Request,
    db: Database,
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> Principal:
    """Authentication for long-lived streams: rate-checked once, holds no in-flight slot."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise Unauthorized("Bearer token required", code="missing_token", headers={"WWW-Authenticate": "Bearer"})
    principal = auth.resolve_principal(db, credentials.credentials)
    limits = _limits(db, principal.tenant_id)
    if limits["state"] == EnforcementState.SUSPENDED.value and not principal.is_platform_admin:
        raise TenantThrottled("Tenant is suspended by the enforcement policy", code="tenant_suspended")
    decision = get_rate_limiter().check(principal.tenant_id, principal.user_id, limits["rps"], limits["burst"])
    if not decision.allowed:
        raise RateLimited("Tenant request rate exceeded", code="rate_limited", headers={"Retry-After": "1"})
    request.state.tenant_id = principal.tenant_id
    return principal


StreamingPrincipal = Annotated[Principal, Depends(streaming_principal)]
