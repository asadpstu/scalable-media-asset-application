"""FastAPI route and OpenAPI contract regressions."""

from app.main import app


def test_no_content_routes_do_not_declare_response_bodies() -> None:
    """Checked via the public OpenAPI contract (route objects are a FastAPI internal)."""
    paths = app.openapi()["paths"]
    no_content = [
        (path, method, operation["responses"]["204"])
        for path, item in paths.items()
        for method, operation in item.items()
        if "204" in operation.get("responses", {})
    ]
    assert {(path, method) for path, method, _ in no_content} >= {
        ("/api/v1/assets/{asset_id}", "delete"),
        ("/api/v1/uploads/{upload_id}", "delete"),
    }
    for path, method, response in no_content:
        assert "content" not in response, f"{method.upper()} {path}: 204 must not declare a body"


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
        "/api/v1/admin/tenants/{tenant_id}/enforcement",
        "/api/v1/system/status",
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


def test_every_error_response_is_a_problem_document() -> None:
    from fastapi.testclient import TestClient

    response = TestClient(app).get("/api/v1/assets/00000000-0000-0000-0000-000000000000")
    assert response.status_code == 401
    body = response.json()
    assert body["code"] == "missing_token"
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.headers["x-request-id"]


def test_opensearch_text_query_tolerates_numeric_metadata() -> None:
    """Fuzzy multi_match over metadata.* must be lenient or numeric fields 400."""
    from unittest.mock import MagicMock

    from app.infra.search import SearchService, encode_cursor
    from app.schemas import AssetSearchRequest

    service = SearchService.__new__(SearchService)
    service.client = MagicMock()
    service.client.search.return_value = {"hits": {"hits": [], "total": {"value": 0}}}
    service.index = "test"
    service.ensure_index = lambda: None
    service._search_opensearch(MagicMock(), "tenant", AssetSearchRequest(query="robot"))
    body = service.client.search.call_args.kwargs["body"]
    fuzzy, metadata, prefix = body["query"]["bool"]["must"][0]["bool"]["should"]
    # typo tolerance is limited to names: fuzzy expansion over every metadata field is costly
    assert "fuzziness" in fuzzy["multi_match"] and "metadata.*" not in fuzzy["multi_match"]["fields"]
    # metadata.* includes numeric/bool fields: the exact match must be lenient or OpenSearch answers 400
    assert metadata["multi_match"]["fields"] == ["metadata.*"] and metadata["multi_match"]["lenient"] is True
    assert "fuzziness" not in metadata["multi_match"]
    # partial words ("thumb" -> "thumbnail.webp") match the way the PostgreSQL fallback does
    assert prefix["multi_match"]["type"] == "bool_prefix"
    assert {"term": {"tenant_id": "tenant"}} in body["query"]["bool"]["filter"]
    assert "aggs" in body  # first page carries facets

    service._search_opensearch(MagicMock(), "tenant", AssetSearchRequest(query="robot", cursor=encode_cursor(["1", "2"])))
    assert "aggs" not in service.client.search.call_args.kwargs["body"]  # later pages skip them


def test_metrics_endpoint_is_scrapeable_with_gzip() -> None:
    """Prometheus sends Accept-Encoding: gzip; the body must decode to exposition text once."""
    from fastapi.testclient import TestClient

    response = TestClient(app).get("/metrics", headers={"Accept-Encoding": "gzip"}, follow_redirects=False)
    assert response.status_code == 200
    assert response.text.startswith("# HELP")  # httpx decodes exactly one gzip layer
    assert "media_server_http_requests_total" in response.text
