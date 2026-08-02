"""FastAPI route and OpenAPI contract regressions."""
from fastapi import status

from app.main import app


def test_no_content_routes_do_not_declare_response_bodies() -> None:
    routes = [
        route
        for route in app.routes
        if getattr(route, "status_code", None) == status.HTTP_204_NO_CONTENT
    ]
    assert routes, "Expected at least one HTTP 204 route"
    for route in routes:
        assert route.response_model is None
        assert route.response_class.__name__ == "Response"


def test_openapi_contains_required_assignment_endpoints() -> None:
    paths = app.openapi()["paths"]
    required = {
        "/api/v1/auth/setup/status",
        "/api/v1/auth/setup",
        "/api/v1/auth/me",
        "/api/v1/admin/tenants",
        "/api/v1/admin/tenants/{tenant_id}/quota",
        "/api/v1/assets",
        "/api/v1/assets/search",
        "/api/v1/assets/{asset_id}/lineage",
        "/api/v1/assets/{asset_id}/ancestors",
        "/api/v1/assets/{asset_id}/descendants",
        "/api/v1/assets/{asset_id}/download",
        "/api/v1/uploads",
        "/api/v1/uploads/{upload_id}/complete",
        "/api/v1/transformations",
        "/api/v1/pipeline-events/stream",
    }
    assert required.issubset(paths)


def test_openapi_exposes_processed_clip_modes() -> None:
    schema = app.openapi()["components"]["schemas"]["UploadCreate"]
    property_schema = schema["properties"]["processed_clip_mode"]
    assert property_schema["default"] == "preview_30s"
    assert set(property_schema["enum"]) == {"preview_3s", "preview_30s", "full", "none"}


def test_openapi_exposes_frame_extraction_modes_and_interval() -> None:
    schema = app.openapi()["components"]["schemas"]["UploadCreate"]
    mode_schema = schema["properties"]["frame_extraction_mode"]
    assert mode_schema["default"] == "representative"
    assert set(mode_schema["enum"]) == {
        "representative",
        "every_second",
        "custom_interval",
        "every_frame",
        "none",
    }
    assert "frame_interval_seconds" in schema["properties"]
