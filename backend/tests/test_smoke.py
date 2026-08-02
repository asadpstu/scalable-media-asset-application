"""Optional container-network integration checks for a user-created workspace."""
import os

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)
EMAIL = os.getenv("SMAS_ADMIN_EMAIL")
PASSWORD = os.getenv("SMAS_ADMIN_PASSWORD")


def auth_headers() -> dict[str, str]:
    if not EMAIL or not PASSWORD:
        pytest.skip("Set SMAS_ADMIN_EMAIL and SMAS_ADMIN_PASSWORD for integration tests")
    response = client.post(
        "/api/v1/auth/login",
        json={"email": EMAIL, "password": PASSWORD},
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def test_health_and_authenticated_catalog_flow() -> None:
    assert client.get("/health/live").status_code == 200
    headers = auth_headers()
    search = client.post(
        "/api/v1/assets/search",
        headers=headers,
        json={"page_size": 10},
    )
    assert search.status_code == 200, search.text
    assert search.json()["search_backend"] in {"opensearch", "postgresql"}
