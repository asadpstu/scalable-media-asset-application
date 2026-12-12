"""Password hashing and JWT issuing/verification.

PyJWT replaces the unmaintained python-jose; the bcrypt library replaces
passlib. Existing ``$2b$`` hashes created by passlib remain valid.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt

from .config import get_settings
from .errors import Unauthorized

BCRYPT_ROUNDS = 12
MAX_PASSWORD_BYTES = 72  # bcrypt ignores input beyond 72 bytes; schemas enforce it.


def hash_password(password: str) -> str:
    encoded = password.encode("utf-8")
    if len(encoded) > MAX_PASSWORD_BYTES:
        raise ValueError("password exceeds 72 bytes")
    return bcrypt.hashpw(encoded, bcrypt.gensalt(rounds=BCRYPT_ROUNDS)).decode("ascii")


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8")[:MAX_PASSWORD_BYTES], hashed.encode("ascii"))
    except ValueError:
        return False


# A constant hash used to equalize timing when the account does not exist.
_DUMMY_HASH = bcrypt.hashpw(b"timing-equalizer", bcrypt.gensalt(rounds=BCRYPT_ROUNDS)).decode()


def burn_password_check() -> None:
    verify_password("timing-equalizer-mismatch", _DUMMY_HASH)


@dataclass(frozen=True)
class TokenClaims:
    user_id: str
    tenant_id: str
    role: str
    session_id: str
    token_version: int


def create_access_token(user_id: str, tenant_id: str, role: str, session_id: str,
                        token_version: int) -> tuple[str, int]:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    lifetime = timedelta(minutes=settings.jwt_expiration_minutes)
    payload = {
        "sub": user_id,
        "tenant_id": tenant_id,
        "role": role,
        "sid": session_id,  # the refresh session (device) this token belongs to
        "tv": token_version,  # user token version: bumped to revoke every token at once
        "iss": settings.jwt_issuer,
        "aud": settings.jwt_audience,
        "iat": now,
        "nbf": now,
        "exp": now + lifetime,
    }
    token = jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)
    return token, int(lifetime.total_seconds())


# A token's signature and claims never change, so a verified token stays valid until its
# own "exp": re-verifying the HMAC on every request is pure CPU. Bounded, per process.
_VERIFIED: OrderedDict[str, tuple[float, TokenClaims]] = OrderedDict()
_VERIFIED_LOCK = threading.Lock()
_VERIFIED_MAX = 20_000


def decode_access_token(token: str) -> TokenClaims:
    now = time.time()
    with _VERIFIED_LOCK:
        hit = _VERIFIED.get(token)
        if hit is not None:
            if hit[0] > now:
                _VERIFIED.move_to_end(token)
                return hit[1]
            del _VERIFIED[token]
    claims, expires_at = _verify(token)
    with _VERIFIED_LOCK:
        _VERIFIED[token] = (expires_at, claims)
        while len(_VERIFIED) > _VERIFIED_MAX:
            _VERIFIED.popitem(last=False)
    return claims


def _verify(token: str) -> tuple[TokenClaims, float]:
    settings = get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],  # explicit allow-list: no "none"/alg confusion
            audience=settings.jwt_audience,
            issuer=settings.jwt_issuer,
            options={"require": ["exp", "iat", "sub", "aud", "iss", "sid", "tv"]},
        )
    except jwt.PyJWTError as exc:
        raise Unauthorized("Invalid or expired token", code="invalid_token") from exc
    tenant_id = payload.get("tenant_id")
    role = payload.get("role")
    session_id, version = payload.get("sid"), payload.get("tv")
    if not isinstance(tenant_id, str) or not isinstance(role, str):
        raise Unauthorized("Token is missing tenant claims", code="invalid_token")
    if not isinstance(session_id, str) or not isinstance(version, int) or isinstance(version, bool):
        raise Unauthorized("Token is missing session claims", code="invalid_token")
    return (TokenClaims(user_id=str(payload["sub"]), tenant_id=tenant_id, role=role, session_id=session_id,
                        token_version=version), float(payload["exp"]))
