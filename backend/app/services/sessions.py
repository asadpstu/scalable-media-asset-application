"""Token lifecycle: sessions, refresh rotation, reuse detection and revocation.

* An **access token** (JWT, 15 min) names its session (``sid``) and the user's token
  version (``tv``). Signature, issuer and audience checks are unchanged.
* A **refresh token** ``rt1.<session>.<generation>.<secret>`` is rotated on every
  use. Only ``HMAC-SHA256(JWT_SECRET, secret)`` is stored, so a database leak yields
  no usable token, and rotating ``JWT_SECRET`` invalidates every refresh token too.
* **Reuse detection:** presenting a generation older than the current one means a
  copy of a rotated token is being replayed, so the whole session (token family)
  is revoked. The one exception is the immediately previous token within
  ``REFRESH_REUSE_GRACE_SECONDS`` of its rotation: two tabs or a retried request
  refreshing at once get ``409 refresh_superseded`` and the session survives.
* **Revocation is immediate:** PostgreSQL is authoritative; every revocation is
  also written to Redis (``rv:s:{tenant}:<sid>`` and ``rv:u:{tenant}:<user>`` =
  current token version) for one access-token lifetime, and the per-request
  admission script, the one Redis call each request already makes, refuses
  revoked tokens. If Redis is unreachable, requests check PostgreSQL instead.
  ``resync_revocations`` re-publishes recent revocations after a Redis restart.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Conflict, Forbidden, NotFound, Unauthorized, ValidationFailed
from app.core.logging import get_logger
from app.core.security import create_access_token, hash_password, verify_password
from app.infra.cache import get_cache, make_redis, principal_key
from app.models import AuthSession, Tenant, User, utc_now

from .events import audit

logger = get_logger(__name__)
PREFIX = "rt1"


@dataclass(frozen=True)
class IssuedTokens:
    access_token: str
    expires_in_seconds: int
    refresh_token: str
    refresh_expires_in_seconds: int
    session_id: str


def revoked_session_key(tenant_id: str, session_id: str) -> str:
    return "rv:s:{" + tenant_id + "}:" + session_id


def user_version_key(tenant_id: str, user_id: str) -> str:
    return "rv:u:{" + tenant_id + "}:" + user_id


def _digest(secret: str) -> str:
    key = get_settings().jwt_secret.encode()
    return hmac.new(key, secret.encode(), hashlib.sha256).hexdigest()


def _new_secret() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()


def _parse(token: str) -> tuple[str, int, str]:
    parts = token.split(".")
    if len(parts) != 4 or parts[0] != PREFIX or not parts[2].isdigit() or len(parts[1]) != 36 or len(parts[3]) < 40:
        raise Unauthorized("Invalid refresh token", code="invalid_refresh_token")
    return parts[1], int(parts[2]), parts[3]


def _publish(keys: dict[str, str]) -> None:
    """Best effort: PostgreSQL stays authoritative and the degraded path reads it."""
    ttl = get_settings().jwt_expiration_minutes * 60 + 60
    try:
        client = make_redis(get_settings().redis_url)
        pipe = client.pipeline(transaction=False)
        for key, value in keys.items():
            pipe.set(key, value, ex=ttl)
        pipe.execute()
    except Exception:
        logger.warning("revocation could not be published to Redis; maintenance will re-publish it")


def _issue(db: Session, user: User, auth_session: AuthSession) -> IssuedTokens:
    settings = get_settings()
    secret = _new_secret()
    auth_session.refresh_hash = _digest(secret)
    access, ttl = create_access_token(user.id, user.tenant_id, user.role, auth_session.id, user.token_version)
    remaining = int((auth_session.expires_at - utc_now()).total_seconds())
    refresh_ttl = max(1, min(remaining, settings.refresh_session_idle_hours * 3600))
    return IssuedTokens(access, ttl, f"{PREFIX}.{auth_session.id}.{auth_session.generation}.{secret}", refresh_ttl,
                        auth_session.id)


def start_session(db: Session, user: User, *, user_agent: str | None, client_ip: str | None) -> IssuedTokens:
    settings = get_settings()
    now = utc_now()
    auth_session = AuthSession(
        user_id=user.id, tenant_id=user.tenant_id, generation=0, refresh_hash="pending",
        idle_expires_at=now + timedelta(hours=settings.refresh_session_idle_hours),
        expires_at=now + timedelta(hours=settings.refresh_session_absolute_hours),
        user_agent=(user_agent or "")[:200] or None, client_ip=(client_ip or "")[:64] or None,
    )
    db.add(auth_session)
    db.flush()
    issued = _issue(db, user, auth_session)
    audit(db, tenant_id=user.tenant_id, actor_user_id=user.id, action="auth.session_start",
          resource_type="auth_session", resource_id=auth_session.id, details={"client_ip": client_ip})
    return issued


def refresh(db: Session, token: str, *, client_ip: str | None) -> IssuedTokens:
    session_id, generation, secret = _parse(token)
    settings = get_settings()
    now = utc_now()
    auth_session = db.get(AuthSession, session_id, with_for_update=True, populate_existing=True)
    if auth_session is None:
        raise Unauthorized("Invalid refresh token", code="invalid_refresh_token")
    if auth_session.revoked_at is not None:
        raise Unauthorized("Session has been signed out", code="session_revoked")
    presented = _digest(secret)
    if generation == auth_session.generation and hmac.compare_digest(presented, auth_session.refresh_hash):
        if now >= auth_session.expires_at or now >= auth_session.idle_expires_at:
            _revoke(db, auth_session, "expired")
            db.commit()
            raise Unauthorized("Session expired; sign in again", code="session_expired")
        user = db.get(User, auth_session.user_id)
        if user is None or not user.is_active or user.tenant_id != auth_session.tenant_id:
            _revoke(db, auth_session, "user_unavailable")
            db.commit()
            raise Unauthorized("User unavailable", code="user_unavailable")
        auth_session.previous_hash = auth_session.refresh_hash
        auth_session.generation += 1
        auth_session.rotated_at = now
        auth_session.last_used_at = now
        auth_session.idle_expires_at = min(auth_session.expires_at,
                                           now + timedelta(hours=settings.refresh_session_idle_hours))
        issued = _issue(db, user, auth_session)
        db.commit()
        return issued
    grace = timedelta(seconds=settings.refresh_reuse_grace_seconds)
    if (generation == auth_session.generation - 1 and auth_session.previous_hash
            and hmac.compare_digest(presented, auth_session.previous_hash)
            and auth_session.rotated_at is not None and now - auth_session.rotated_at <= grace):
        raise Conflict("This refresh token was just rotated by a concurrent request; use the newer one",
                       code="refresh_superseded")
    if generation < auth_session.generation:
        # A rotated token came back: someone holds a copy. Kill the whole family.
        _revoke(db, auth_session, "reuse_detected")
        audit(db, tenant_id=auth_session.tenant_id, actor_user_id=auth_session.user_id,
              action="auth.refresh_reuse_detected", resource_type="auth_session", resource_id=auth_session.id,
              details={"presented_generation": generation, "current_generation": auth_session.generation,
                       "client_ip": client_ip})
        db.commit()
        raise Unauthorized("Refresh token reuse detected; all tokens of this session were revoked",
                           code="refresh_token_reused")
    raise Unauthorized("Invalid refresh token", code="invalid_refresh_token")


def _revoke(db: Session, auth_session: AuthSession, reason: str) -> None:
    if auth_session.revoked_at is None:
        auth_session.revoked_at = utc_now()
        auth_session.revoked_reason = reason
    _publish({revoked_session_key(auth_session.tenant_id, auth_session.id): reason})


def logout(db: Session, user_id: str, session_id: str) -> None:
    auth_session = db.get(AuthSession, session_id, with_for_update=True)
    if auth_session is None or auth_session.user_id != user_id:
        return  # nothing of the caller's to revoke; never reveal other sessions
    _revoke(db, auth_session, "logout")
    audit(db, tenant_id=auth_session.tenant_id, actor_user_id=user_id, action="auth.logout",
          resource_type="auth_session", resource_id=session_id)
    db.commit()


def revoke_own_session(db: Session, user_id: str, session_id: str) -> None:
    """Sign out one of the caller's own sessions (another browser or device)."""
    auth_session = db.get(AuthSession, session_id)
    if auth_session is None or auth_session.user_id != user_id or auth_session.revoked_at is not None:
        raise NotFound("Session not found", code="session_not_found")  # same answer for someone else's
    logout(db, user_id, session_id)


def revoke_user_tokens(db: Session, user: User, reason: str, *, keep_session: str | None = None) -> int:
    """Invalidate every access token (version bump) and every other refresh session of ``user``."""
    user.token_version = (user.token_version or 0) + 1
    now = utc_now()
    revoked = list(db.scalars(select(AuthSession).where(
        AuthSession.user_id == user.id, AuthSession.revoked_at.is_(None),
        AuthSession.id != (keep_session or ""))))
    db.execute(update(AuthSession).where(AuthSession.id.in_([s.id for s in revoked]))
               .values(revoked_at=now, revoked_reason=reason).execution_options(synchronize_session=False))
    keys = {revoked_session_key(user.tenant_id, s.id): reason for s in revoked}
    keys[user_version_key(user.tenant_id, user.id)] = str(user.token_version)
    db.flush()
    _publish(keys)
    get_cache().delete(principal_key(user.id))
    return len(revoked)


def logout_all(db: Session, user_id: str) -> int:
    user = db.get(User, user_id, with_for_update=True)
    if user is None:
        return 0
    count = revoke_user_tokens(db, user, "logout_all")
    audit(db, tenant_id=user.tenant_id, actor_user_id=user.id, action="auth.logout_all",
          resource_type="user", resource_id=user.id, details={"sessions": count})
    db.commit()
    return count


def change_password(db: Session, user_id: str, current: str, new: str, *, user_agent: str | None,
                    client_ip: str | None) -> IssuedTokens:
    user = db.get(User, user_id, with_for_update=True)
    if user is None or not user.is_active:
        raise Unauthorized("User unavailable", code="user_unavailable")
    if not verify_password(current, user.password_hash):
        raise Unauthorized("Current password is incorrect", code="invalid_credentials")
    if current == new:
        raise ValidationFailed("The new password must differ from the current one", code="password_unchanged")
    user.password_hash = hash_password(new)
    count = revoke_user_tokens(db, user, "password_change")
    audit(db, tenant_id=user.tenant_id, actor_user_id=user.id, action="auth.password_change",
          resource_type="user", resource_id=user.id, details={"sessions_revoked": count})
    issued = start_session(db, user, user_agent=user_agent, client_ip=client_ip)
    db.commit()
    return issued


def set_user_active(db: Session, admin_user_id: str, user_id: str, active: bool) -> User:
    user = db.get(User, user_id, with_for_update=True)
    if user is None:
        raise NotFound("User not found", code="user_not_found")
    if user.id == admin_user_id and not active:
        raise Forbidden("Administrators cannot disable their own account", code="self_disable")
    if user.is_active != active:
        user.is_active = active
        if not active:
            revoke_user_tokens(db, user, "disabled")
        audit(db, tenant_id=user.tenant_id, actor_user_id=admin_user_id,
              action="user.enable" if active else "user.disable", resource_type="user", resource_id=user.id)
    db.commit()
    get_cache().delete(principal_key(user.id))
    return user


def list_users(db: Session, tenant_id: str) -> list[User]:
    if db.get(Tenant, tenant_id) is None:
        raise NotFound("Tenant not found", code="tenant_not_found")
    return list(db.scalars(select(User).where(User.tenant_id == tenant_id).order_by(User.email)))


def list_sessions(db: Session, user_id: str) -> list[AuthSession]:
    now = utc_now()
    return list(db.scalars(select(AuthSession).where(
        AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None), AuthSession.expires_at > now)
        .order_by(AuthSession.last_used_at.desc())))


def is_revoked_in_db(db: Session, user_id: str, session_id: str, token_version: int) -> bool:
    """The authoritative check, used when Redis cannot answer."""
    row = db.execute(
        select(User.is_active, User.token_version, AuthSession.revoked_at)
        .select_from(User).outerjoin(AuthSession, AuthSession.id == session_id)
        .where(User.id == user_id)
    ).first()
    if row is None:
        return True
    active, version, revoked_at = row
    return (not active) or version != token_version or revoked_at is not None


def resync_revocations(db: Session) -> int:
    """Re-publish revocations still inside one access-token lifetime (after a Redis restart)."""
    window = utc_now() - timedelta(minutes=get_settings().jwt_expiration_minutes + 1)
    keys: dict[str, str] = {}
    for auth_session in db.scalars(select(AuthSession).where(AuthSession.revoked_at >= window)):
        keys[revoked_session_key(auth_session.tenant_id, auth_session.id)] = auth_session.revoked_reason or "revoked"
        user = db.get(User, auth_session.user_id)
        if user is not None:
            keys[user_version_key(user.tenant_id, user.id)] = str(user.token_version)
    if keys:
        _publish(keys)
    return len(keys)
