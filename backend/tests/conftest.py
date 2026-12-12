"""Shared fixtures.

Unit tests need nothing external. Integration tests (``tests/integration``)
run against the real PostgreSQL, Redis and MinIO started by
``docker-compose.test.yml``; they are skipped automatically elsewhere.
"""
from __future__ import annotations

import os
import uuid
from collections.abc import Iterator

import pytest

POSTGRES = os.environ.get("DATABASE_URL", "").startswith("postgresql")


def pytest_collection_modifyitems(config, items) -> None:
    for item in items:
        if "/integration/" in str(item.fspath):
            item.add_marker(pytest.mark.integration)
            if not POSTGRES:
                item.add_marker(pytest.mark.skip(reason="integration tests need docker-compose.test.yml"))


@pytest.fixture(scope="session")
def migrated_database() -> Iterator[None]:
    """Fresh schema built by the real migration chain (not create_all)."""
    from alembic.config import Config
    from sqlalchemy import text

    from alembic import command
    from app.db.session import engine

    with engine.begin() as connection:
        connection.execute(text("DROP SCHEMA public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))
    config = Config(os.path.join(os.path.dirname(os.path.dirname(__file__)), "alembic.ini"))
    config.set_main_option("script_location", os.path.join(os.path.dirname(os.path.dirname(__file__)), "alembic"))
    command.upgrade(config, "head")
    from app.infra.storage import get_storage

    get_storage("api").ensure_bucket()
    yield


@pytest.fixture()
def clean_state(migrated_database) -> Iterator[None]:
    from sqlalchemy import text

    from app.core.config import get_settings
    from app.db.base import Base
    from app.db.session import engine
    from app.infra.cache import get_cache, make_redis

    tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
    with engine.begin() as connection:
        connection.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    settings = get_settings()
    for url in {settings.redis_url, settings.broker_url}:
        make_redis(url).flushdb()
    cache = get_cache()
    cache.local._data.clear()
    yield


@pytest.fixture()
def client(clean_state):
    from fastapi.testclient import TestClient

    from app.main import app

    with TestClient(app) as test_client:
        yield test_client


class Workspace:
    def __init__(self, client, token: str, tenant_id: str, email: str, password: str) -> None:
        self.client = client
        self.token = token
        self.tenant_id = tenant_id
        self.email = email
        self.password = password

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    def put_object(self, name: str, body: bytes, content_type: str = "application/octet-stream") -> str:
        from app.infra.storage import get_storage

        key = f"{self.tenant_id}/test/{uuid.uuid4().hex}/{name}"
        get_storage("api").put_bytes(key, body, content_type)
        return key

    def register(self, name: str = "file.bin", body: bytes = b"x" * 64, *, asset_type: str = "raw_file",
                 media_type: str = "application/octet-stream", metadata: dict | None = None,
                 visibility: str = "private") -> dict:
        key = self.put_object(name, body, media_type)
        response = self.client.post(
            "/api/v1/assets",
            headers=self.headers,
            json={"asset_type": asset_type, "media_type": media_type, "filename": name, "object_key": key,
                  "size_bytes": len(body), "metadata": metadata or {}, "visibility": visibility},
        )
        assert response.status_code == 201, response.text
        return response.json()

    def link(self, inputs: list[str], outputs: list[str], type_: str = "derive", expect: int = 201) -> dict:
        response = self.client.post(
            "/api/v1/transformations",
            headers=self.headers,
            json={"type": type_, "inputs": [{"asset_id": i} for i in inputs],
                  "outputs": [{"asset_id": o, "role": "output"} for o in outputs]},
        )
        assert response.status_code == expect, response.text
        return response.json()


@pytest.fixture()
def admin(client) -> Workspace:
    email, password = f"admin-{uuid.uuid4().hex[:8]}@example.com", "correct-horse-battery-1"
    response = client.post("/api/v1/auth/setup",
                           json={"tenant_name": "Platform", "admin_email": email, "password": password})
    assert response.status_code == 201, response.text
    token = response.json()["access_token"]
    me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).json()
    return Workspace(client, token, me["tenant_id"], email, password)


@pytest.fixture()
def make_tenant(client, admin):
    def factory(name: str | None = None, **quota) -> Workspace:
        email, password = f"user-{uuid.uuid4().hex[:8]}@example.com", "another-strong-pass-9"
        response = client.post(
            "/api/v1/admin/tenants",
            headers=admin.headers,
            json={"name": name or f"tenant-{uuid.uuid4().hex[:8]}", "admin_email": email, "admin_password": password, **quota},
        )
        assert response.status_code == 201, response.text
        tenant_id = response.json()["id"]
        login = client.post("/api/v1/auth/login", json={"email": email, "password": password})
        assert login.status_code == 200, login.text
        return Workspace(client, login.json()["access_token"], tenant_id, email, password)

    return factory
