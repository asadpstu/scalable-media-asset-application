"""Token lifecycle: refresh rotation, reuse detection and immediate revocation.

Real PostgreSQL and Redis. Cookie tests use an ``https://`` test client so the
``Secure`` cookie flag stays on, exactly as in production.
"""
from __future__ import annotations

import threading
import time
import uuid

import pytest

BODY = {"X-Token-Transport": "body"}


@pytest.fixture()
def browser(clean_state):
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app, base_url="https://testserver") as client:
        yield client


def _user(client, admin, make_tenant=None):
    """A fresh user of a new workspace: (email, password, tenant_id)."""
    email, password = f"u-{uuid.uuid4().hex[:8]}@example.com", "session-test-password-1"
    created = client.post("/api/v1/admin/tenants", headers=admin.headers, json={
        "name": f"t-{uuid.uuid4().hex[:8]}", "admin_email": email, "admin_password": password})
    assert created.status_code == 201, created.text
    return email, password, created.json()["id"]


def _login(client, email, password, headers=None):
    response = client.post("/api/v1/auth/login", json={"email": email, "password": password}, headers=headers or BODY)
    assert response.status_code == 200, response.text
    return response.json()


def _me(client, access: str):
    return client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {access}"})


def _refresh(client, token: str):
    return client.post("/api/v1/auth/refresh", json={"refresh_token": token}, headers=BODY)


def test_login_issues_short_lived_access_and_a_hashed_refresh_token(client, admin) -> None:
    from app.db.session import SessionLocal
    from app.models import AuthSession

    email, password, _ = _user(client, admin)
    tokens = _login(client, email, password)
    assert tokens["expires_in_seconds"] == 15 * 60 and tokens["refresh_token"].startswith("rt1.")
    assert _me(client, tokens["access_token"]).status_code == 200
    with SessionLocal() as db:
        row = db.get(AuthSession, tokens["session_id"])
        secret = tokens["refresh_token"].split(".")[3]
        assert row.refresh_hash != secret and secret not in row.refresh_hash, "refresh tokens are never stored"


def test_expired_access_token_is_refused(client, admin, monkeypatch) -> None:
    from app.core import security

    email, password, _ = _user(client, admin)
    tokens = _login(client, email, password)
    claims = security.decode_access_token(tokens["access_token"])
    monkeypatch.setattr(security, "timedelta", lambda **_: __import__("datetime").timedelta(seconds=1))
    short, _ = security.create_access_token(claims.user_id, claims.tenant_id, claims.role, claims.session_id,
                                            claims.token_version)
    time.sleep(2.1)
    refused = _me(client, short)
    assert refused.status_code == 401 and refused.json()["code"] == "invalid_token"


def test_refresh_rotates_and_reuse_revokes_the_family(client, admin) -> None:
    email, password, _ = _user(client, admin)
    first = _login(client, email, password)
    second = _refresh(client, first["refresh_token"])
    assert second.status_code == 200 and second.json()["refresh_token"] != first["refresh_token"]
    assert _me(client, second.json()["access_token"]).status_code == 200

    from app.db.session import SessionLocal
    from app.models import AuthSession

    with SessionLocal() as db:  # move past the concurrency grace window
        row = db.get(AuthSession, first["session_id"])
        row.rotated_at = row.rotated_at.replace(year=row.rotated_at.year - 1)
        db.commit()
    replay = _refresh(client, first["refresh_token"])
    assert replay.status_code == 401 and replay.json()["code"] == "refresh_token_reused"
    after = _refresh(client, second.json()["refresh_token"])
    assert after.status_code == 401 and after.json()["code"] == "session_revoked", "the whole family is revoked"
    assert _me(client, second.json()["access_token"]).status_code == 401, "its access tokens die at once too"
    assert _me(client, first["access_token"]).json()["code"] == "token_revoked"


def test_concurrent_refresh_succeeds_once_and_keeps_the_session(client, admin) -> None:
    email, password, _ = _user(client, admin)
    tokens = _login(client, email, password)
    results: list = []
    barrier = threading.Barrier(6)

    def go() -> None:
        barrier.wait()
        results.append(_refresh(client, tokens["refresh_token"]))

    threads = [threading.Thread(target=go) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    codes = sorted(r.status_code for r in results)
    assert codes.count(200) == 1 and codes.count(409) == 5, codes
    winner = next(r for r in results if r.status_code == 200).json()
    assert _refresh(client, winner["refresh_token"]).status_code == 200, "the session survived the race"


def test_logout_revokes_this_session_only(client, admin) -> None:
    email, password, _ = _user(client, admin)
    laptop, phone = _login(client, email, password), _login(client, email, password)
    out = client.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {laptop['access_token']}"})
    assert out.status_code == 204
    assert _me(client, laptop["access_token"]).json()["code"] == "token_revoked"
    assert _refresh(client, laptop["refresh_token"]).json()["code"] == "session_revoked"
    assert _me(client, phone["access_token"]).status_code == 200, "other devices stay signed in"


def test_logout_all_revokes_every_session_and_token(client, admin) -> None:
    email, password, _ = _user(client, admin)
    a, b = _login(client, email, password), _login(client, email, password)
    out = client.post("/api/v1/auth/logout-all", headers={"Authorization": f"Bearer {a['access_token']}"})
    assert out.status_code == 204
    for tokens in (a, b):
        assert _me(client, tokens["access_token"]).status_code == 401
        assert _refresh(client, tokens["refresh_token"]).status_code == 401
    assert _me(client, _login(client, email, password)["access_token"]).status_code == 200


def test_disabling_a_user_is_immediate_despite_the_principal_cache(client, admin) -> None:
    email, password, tenant_id = _user(client, admin)
    tokens = _login(client, email, password)
    assert _me(client, tokens["access_token"]).status_code == 200  # principal now cached in every layer
    users = client.get(f"/api/v1/admin/tenants/{tenant_id}/users", headers=admin.headers).json()
    disabled = client.patch(f"/api/v1/admin/users/{users[0]['id']}", headers=admin.headers, json={"is_active": False})
    assert disabled.status_code == 200 and disabled.json()["is_active"] is False
    assert _me(client, tokens["access_token"]).status_code == 401, "no 30 s cache window"
    assert _refresh(client, tokens["refresh_token"]).status_code == 401
    relogin = client.post("/api/v1/auth/login", json={"email": email, "password": password}, headers=BODY)
    assert relogin.status_code == 401

    client.patch(f"/api/v1/admin/users/{users[0]['id']}", headers=admin.headers, json={"is_active": True})
    assert _me(client, _login(client, email, password)["access_token"]).status_code == 200


def test_admins_cannot_disable_themselves_and_users_cannot_disable_anyone(client, admin, make_tenant) -> None:
    me = client.get("/api/v1/auth/me", headers=admin.headers).json()
    self_disable = client.patch(f"/api/v1/admin/users/{me['id']}", headers=admin.headers, json={"is_active": False})
    assert self_disable.status_code == 403
    other = make_tenant()
    refused = client.patch(f"/api/v1/admin/users/{me['id']}", headers=other.headers, json={"is_active": False})
    assert refused.status_code == 403


def test_password_change_signs_out_every_other_session(client, admin) -> None:
    email, password, _ = _user(client, admin)
    old_device, current = _login(client, email, password), _login(client, email, password)
    changed = client.post("/api/v1/auth/password", headers={"Authorization": f"Bearer {current['access_token']}", **BODY},
                          json={"current_password": password, "new_password": "a-brand-new-password-2"})
    assert changed.status_code == 200, changed.text
    assert _me(client, old_device["access_token"]).status_code == 401
    assert _me(client, current["access_token"]).status_code == 401, "tokens of the old version are dead too"
    assert _me(client, changed.json()["access_token"]).status_code == 200
    assert client.post("/api/v1/auth/login", json={"email": email, "password": password},
                       headers=BODY).status_code == 401
    wrong = client.post("/api/v1/auth/password", headers={"Authorization": f"Bearer {changed.json()['access_token']}"},
                        json={"current_password": "not-the-password-xx", "new_password": "another-password-33"})
    assert wrong.status_code == 401


def test_expired_refresh_session_is_refused(client, admin) -> None:
    from app.db.session import SessionLocal
    from app.models import AuthSession, utc_now

    email, password, _ = _user(client, admin)
    tokens = _login(client, email, password)
    with SessionLocal() as db:
        row = db.get(AuthSession, tokens["session_id"])
        row.idle_expires_at = utc_now().replace(year=2000)
        db.commit()
    expired = _refresh(client, tokens["refresh_token"])
    assert expired.status_code == 401 and expired.json()["code"] == "session_expired"


# readable ids: token-shaped strings must not end up in test names and reports
@pytest.mark.parametrize("token", ["", "rt1.x.0.y", "rt1." + "a" * 36 + ".0." + "b" * 43, "garbage"],
                         ids=["empty", "short-fields", "well-formed-unknown", "garbage"])
def test_malformed_refresh_tokens_are_refused(client, token: str) -> None:
    response = _refresh(client, token)
    assert response.status_code == 401


def test_sessions_never_cross_tenants(client, admin, make_tenant) -> None:
    """A session row belonging to another tenant's user cannot be used or revoked by this user."""
    email_a, password_a, _ = _user(client, admin)
    email_b, password_b, _ = _user(client, admin)
    a, b = _login(client, email_a, password_a), _login(client, email_b, password_b)
    listed = client.get("/api/v1/auth/sessions", headers={"Authorization": f"Bearer {a['access_token']}"}).json()
    assert [s["id"] for s in listed] == [a["session_id"]] and listed[0]["current"] is True

    from app.core import security

    claims = security.decode_access_token(a["access_token"])
    forged, _ = security.create_access_token(claims.user_id, claims.tenant_id, claims.role, b["session_id"], 0)
    client.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {forged}"})
    assert _me(client, b["access_token"]).status_code == 200, "another user's session was revoked"

    from app.db.session import SessionLocal
    from app.models import AuthSession

    with SessionLocal() as db:  # a refresh row whose tenant no longer matches its user
        row = db.get(AuthSession, a["session_id"])
        row.tenant_id = make_tenant().tenant_id
        db.commit()
    assert _refresh(client, a["refresh_token"]).status_code == 401


def test_revocation_falls_back_to_postgres_when_redis_is_down(client, admin, monkeypatch) -> None:
    from app.core.config import get_settings
    from app.infra import ratelimit

    email, password, _ = _user(client, admin)
    tokens = _login(client, email, password)
    client.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {tokens['access_token']}"})
    monkeypatch.setattr(get_settings(), "redis_url", "redis://127.0.0.1:1/0")
    monkeypatch.setattr(ratelimit, "_limiter", None, raising=False)
    from app.infra.ratelimit import RateLimiter

    monkeypatch.setattr(ratelimit, "get_rate_limiter", lambda: RateLimiter(redis_url="redis://127.0.0.1:1/0"))
    from app.api import deps

    monkeypatch.setattr(deps, "get_rate_limiter", ratelimit.get_rate_limiter)
    refused = _me(client, tokens["access_token"])
    assert refused.status_code == 401 and refused.json()["code"] == "token_revoked"


def test_maintenance_republishes_revocations_after_a_redis_flush(client, admin) -> None:
    from app.core.config import get_settings
    from app.infra.cache import make_redis
    from app.workers.maintenance import maintain_sessions

    email, password, _ = _user(client, admin)
    tokens = _login(client, email, password)
    client.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {tokens['access_token']}"})
    make_redis(get_settings().redis_url).flushdb()  # Redis restarted empty
    assert maintain_sessions() >= 1
    assert _me(client, tokens["access_token"]).status_code == 401


def test_browser_cookie_flow_with_csrf_header(browser, client, admin) -> None:
    email, password, _ = _user(client, admin)
    login = browser.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert login.status_code == 200 and login.json().get("refresh_token") is None, "browsers never see it"
    cookie = login.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=strict" in cookie and "path=/api/v1/auth" in cookie

    forged = browser.post("/api/v1/auth/refresh")
    assert forged.status_code == 403 and forged.json()["code"] == "csrf_header_missing"
    rotated = browser.post("/api/v1/auth/refresh", headers={"X-Requested-With": "smas-console"})
    assert rotated.status_code == 200 and "set-cookie" in rotated.headers
    out = browser.post("/api/v1/auth/logout",
                       headers={"Authorization": f"Bearer {rotated.json()['access_token']}"})
    assert out.status_code == 204 and "max-age=0" in out.headers["set-cookie"].lower()
    gone = browser.post("/api/v1/auth/refresh", headers={"X-Requested-With": "smas-console"})
    assert gone.status_code == 401


def test_a_user_can_sign_out_one_other_session_but_never_someone_elses(client, admin) -> None:
    email, password, _ = _user(client, admin)
    laptop = _login(client, email, password)
    phone = _login(client, email, password)
    auth = {"Authorization": f"Bearer {laptop['access_token']}"}
    listed = client.get("/api/v1/auth/sessions", headers=auth).json()
    assert {s["id"] for s in listed} >= {laptop["session_id"], phone["session_id"]}
    assert [s["current"] for s in listed if s["id"] == laptop["session_id"]] == [True]

    assert client.delete(f"/api/v1/auth/sessions/{phone['session_id']}", headers=auth).status_code == 204
    assert _me(client, phone["access_token"]).status_code == 401, "revocation is immediate"
    assert _refresh(client, phone["refresh_token"]).status_code == 401
    assert _me(client, laptop["access_token"]).status_code == 200, "the caller stays signed in"
    again = client.delete(f"/api/v1/auth/sessions/{phone['session_id']}", headers=auth)
    assert again.status_code == 404 and again.json()["code"] == "session_not_found"

    other_email, other_password, _ = _user(client, admin)
    other = _login(client, other_email, other_password)
    probe = client.delete(f"/api/v1/auth/sessions/{other['session_id']}", headers=auth)
    assert probe.status_code == 404, "another user's session is indistinguishable from a missing one"
    assert _me(client, other["access_token"]).status_code == 200
