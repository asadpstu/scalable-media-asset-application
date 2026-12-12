"""Authentication: first-run setup, login and cached principal resolution."""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Conflict, Forbidden, RateLimited, Unauthorized
from app.core.security import burn_password_check, decode_access_token, hash_password, verify_password
from app.db.session import is_postgres
from app.infra.cache import get_cache, principal_key
from app.infra.ratelimit import get_rate_limiter
from app.models import Tenant, User
from app.schemas import SetupRequest

from . import sessions, tenancy
from .events import audit
from .sessions import IssuedTokens


@dataclass(frozen=True)
class Principal:
    """Authenticated caller; cached briefly so hot reads skip the users table."""

    user_id: str
    tenant_id: str
    role: str
    email: str

    @property
    def is_platform_admin(self) -> bool:
        return self.role == "platform_admin"


def setup_required(db: Session) -> bool:
    return int(db.scalar(select(func.count()).select_from(User)) or 0) == 0


def setup_workspace(db: Session, request: SetupRequest, *, client_ip: str | None = None,
                    user_agent: str | None = None) -> IssuedTokens:
    if is_postgres(db):  # serialize first-run setup across API replicas
        db.execute(text("SELECT pg_advisory_xact_lock(730031)"))
    if not setup_required(db):
        raise Conflict("Application setup is already complete", code="setup_complete")
    tenant = Tenant(name=request.tenant_name.strip())
    db.add(tenant)
    db.flush()
    tenancy.ensure_quota(db, tenant.id)
    tenancy.ensure_usage(db, tenant.id)
    user = User(
        tenant_id=tenant.id, email=request.admin_email, password_hash=hash_password(request.password), role="platform_admin"
    )
    db.add(user)
    db.flush()
    audit(db, tenant_id=tenant.id, actor_user_id=user.id, action="workspace.setup", resource_type="tenant", resource_id=tenant.id)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise Conflict("Workspace or administrator already exists") from exc
    issued = sessions.start_session(db, user, user_agent=user_agent, client_ip=client_ip)
    db.commit()
    return issued


def login(db: Session, email: str, password: str, client_ip: str, user_agent: str | None = None) -> IssuedTokens:
    normalized = email.strip().lower()
    limiter = get_rate_limiter()
    if not (limiter.check_login(f"ip:{client_ip}") and limiter.check_login(f"email:{normalized}")):
        raise RateLimited("Too many login attempts; try again later", code="login_rate_limited", headers={"Retry-After": "60"})
    user = db.scalar(select(User).where(User.email == normalized))
    if user is None:
        burn_password_check()  # equalize timing: no account enumeration
        raise Unauthorized("Invalid credentials", code="invalid_credentials")
    if not verify_password(password, user.password_hash) or not user.is_active:
        raise Unauthorized("Invalid credentials", code="invalid_credentials")
    issued = sessions.start_session(db, user, user_agent=user_agent, client_ip=client_ip)
    db.commit()
    return issued


def cached_principal(token: str) -> Principal | None:
    """Hot path without I/O: verified token + this process's principal cache, or None."""
    claims = decode_access_token(token)
    cached = get_cache().local.get(principal_key(claims.user_id))
    if cached is None:
        return None
    if cached["tenant_id"] != claims.tenant_id:
        raise Unauthorized("Invalid tenant claim", code="invalid_token")
    return Principal(**cached)


def resolve_principal(db: Session, token: str) -> Principal:
    claims = decode_access_token(token)
    cache = get_cache()
    key = principal_key(claims.user_id)
    cached = cache.get_json(key, local=True)
    if cached is None:
        user = db.get(User, claims.user_id)
        if user is None or not user.is_active:
            raise Unauthorized("User unavailable", code="user_unavailable")
        cached = {"user_id": user.id, "tenant_id": user.tenant_id, "role": user.role, "email": user.email}
        cache.set_json(key, cached, get_settings().principal_cache_ttl_seconds, local=True)
    if cached["tenant_id"] != claims.tenant_id:
        raise Unauthorized("Invalid tenant claim", code="invalid_token")
    return Principal(**cached)


def require_platform_admin(principal: Principal) -> Principal:
    if not principal.is_platform_admin:
        raise Forbidden("Platform administrator role required", code="admin_required")
    return principal
