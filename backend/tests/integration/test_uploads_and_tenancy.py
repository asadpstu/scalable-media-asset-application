"""Multipart uploads against MinIO, quota reservation, isolation and enforcement."""
from __future__ import annotations

import httpx


def _upload(ws, data: bytes, *, declared: int | None = None, profile: str = "upload_only") -> tuple[dict, httpx.Response]:
    created = ws.client.post("/api/v1/uploads", headers=ws.headers, json={
        "filename": "data.bin", "media_type": "application/octet-stream", "asset_type": "raw_file",
        "size_bytes": declared or len(data), "processing_profile": profile})
    assert created.status_code == 201, created.text
    body = created.json()
    put = httpx.put(body["parts"][0]["url"], content=data)
    return body, put


def test_upload_resume_state_and_completion(admin) -> None:
    body, put = _upload(admin, b"hello world" * 100)
    assert put.status_code == 200
    usage = admin.client.get("/api/v1/tenant/usage", headers=admin.headers).json()
    assert usage["storage_bytes"] == 1100 and usage["active_uploads"] == 1  # reserved at creation
    recorded = admin.client.put(f"/api/v1/uploads/{body['upload_id']}/parts/1", headers=admin.headers,
                                json={"etag": put.headers["etag"], "size_bytes": 1100})
    assert recorded.status_code == 200
    state = admin.client.get(f"/api/v1/uploads/{body['upload_id']}", headers=admin.headers).json()
    assert state["progress_percent"] == 100 and state["expires_at"]
    done = admin.client.post(f"/api/v1/uploads/{body['upload_id']}/complete", headers=admin.headers, json={})
    assert done.status_code == 200, done.text
    assert done.json()["asset"]["status"] == "available" and done.json()["pipeline_execution"] is None
    again = admin.client.post(f"/api/v1/uploads/{body['upload_id']}/complete", headers=admin.headers, json={})
    assert again.status_code == 200 and again.json()["asset"]["id"] == done.json()["asset"]["id"]
    usage = admin.client.get("/api/v1/tenant/usage", headers=admin.headers).json()
    assert usage["storage_bytes"] == 1100 and usage["active_uploads"] == 0


def test_completion_reconciles_parts_from_storage(admin) -> None:
    """The browser lost the part ACK: S3's ListParts is authoritative."""
    body, put = _upload(admin, b"z" * 2048)
    assert put.status_code == 200
    done = admin.client.post(f"/api/v1/uploads/{body['upload_id']}/complete", headers=admin.headers, json={})
    assert done.status_code == 200, done.text


def test_size_mismatch_is_rejected_and_reservation_released(admin) -> None:
    body, put = _upload(admin, b"a" * 100, declared=200)
    assert put.status_code == 200
    done = admin.client.post(f"/api/v1/uploads/{body['upload_id']}/complete", headers=admin.headers, json={})
    assert done.status_code == 409 and done.json()["code"] == "upload_size_mismatch"
    assert admin.client.get("/api/v1/tenant/usage", headers=admin.headers).json()["storage_bytes"] == 0


def test_abort_releases_reservation(admin) -> None:
    body, _ = _upload(admin, b"q" * 10)
    assert admin.client.delete(f"/api/v1/uploads/{body['upload_id']}", headers=admin.headers).status_code == 204
    usage = admin.client.get("/api/v1/tenant/usage", headers=admin.headers).json()
    assert usage["storage_bytes"] == 0 and usage["active_uploads"] == 0


def test_storage_quota_is_enforced_atomically(admin, make_tenant) -> None:
    tenant = make_tenant(max_storage_bytes=1024**3)
    big = tenant.client.post("/api/v1/uploads", headers=tenant.headers, json={
        "filename": "big.bin", "media_type": "application/octet-stream", "asset_type": "raw_file",
        "size_bytes": 1024**3 - 10, "processing_profile": "upload_only"})
    assert big.status_code == 201
    over = tenant.client.post("/api/v1/uploads", headers=tenant.headers, json={
        "filename": "more.bin", "media_type": "application/octet-stream", "asset_type": "raw_file",
        "size_bytes": 100, "processing_profile": "upload_only"})
    assert over.status_code == 429 and over.json()["code"] == "storage_quota_exceeded"


def test_tenants_are_isolated(admin, make_tenant) -> None:
    other = make_tenant()
    mine = admin.register("private.bin")
    assert other.client.get(f"/api/v1/assets/{mine['id']}", headers=other.headers).status_code == 404
    assert other.client.get(f"/api/v1/assets/{mine['id']}/download", headers=other.headers).status_code == 404
    found = other.client.post("/api/v1/assets/search", headers=other.headers, json={"include_total": True}).json()
    assert found["total"] == 0
    assert other.client.get("/api/v1/admin/tenants", headers=other.headers).status_code == 403


def test_rate_limit_returns_retry_after(admin, make_tenant) -> None:
    tenant = make_tenant(requests_per_second=1, burst=2)
    statuses = [tenant.client.get("/api/v1/tenant/usage", headers=tenant.headers).status_code for _ in range(5)]
    assert 429 in statuses
    limited = tenant.client.get("/api/v1/tenant/usage", headers=tenant.headers)
    if limited.status_code == 429:
        assert int(limited.headers["retry-after"]) >= 1
        assert limited.json()["code"] == "rate_limited"
    # another tenant is unaffected by the noisy one
    assert admin.client.get("/api/v1/tenant/usage", headers=admin.headers).status_code == 200


def test_suspend_and_restore_tenant(admin, make_tenant) -> None:
    tenant = make_tenant()
    suspended = admin.client.post(f"/api/v1/admin/tenants/{tenant.tenant_id}/enforcement", headers=admin.headers,
                                  json={"action": "suspend", "reason": "abusive traffic"})
    assert suspended.status_code == 200 and suspended.json()["enforcement"]["state"] == "suspended"
    blocked = tenant.client.get("/api/v1/tenant/usage", headers=tenant.headers)
    assert blocked.status_code == 429 and blocked.json()["code"] == "tenant_suspended"
    assert admin.client.get("/api/v1/tenant/usage", headers=admin.headers).status_code == 200
    restored = admin.client.post(f"/api/v1/admin/tenants/{tenant.tenant_id}/enforcement", headers=admin.headers,
                                 json={"action": "restore", "reason": "resolved"})
    assert restored.json()["enforcement"]["state"] == "normal"
    assert tenant.client.get("/api/v1/tenant/usage", headers=tenant.headers).status_code == 200


def test_login_is_rate_limited_and_does_not_enumerate(admin) -> None:
    unknown = admin.client.post("/api/v1/auth/login", json={"email": "nobody@example.com", "password": "x" * 12})
    wrong = admin.client.post("/api/v1/auth/login", json={"email": admin.email, "password": "x" * 12})
    assert unknown.status_code == wrong.status_code == 401
    assert unknown.json()["detail"] == wrong.json()["detail"]
    codes = [admin.client.post("/api/v1/auth/login", json={"email": admin.email, "password": "y" * 12}).status_code
             for _ in range(12)]
    assert codes[-1] == 429
