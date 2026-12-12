"""HTTP/REST conventions the API promises: collections, Location, conditional requests, naming, async statuses."""
from __future__ import annotations

from app.db.session import SessionLocal
from app.models import PipelineExecution


def test_assets_collection_supports_get_with_query_filters(admin) -> None:
    raw = admin.register("clip.mp4", b"v", media_type="video/mp4", asset_type="raw_video")
    admin.register("notes.txt", b"n")
    listed = admin.client.get("/api/v1/assets", headers=admin.headers, params={"asset_type": "raw_video", "page_size": 10})
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["items"]] == [raw["id"]]


def test_created_resources_are_addressable_through_location(admin) -> None:
    a, b = admin.register("a.bin")["id"], admin.register("b.bin")["id"]
    created = admin.client.post("/api/v1/transformations", headers=admin.headers,
                                json={"type": "derive", "inputs": [{"asset_id": a}], "outputs": [{"asset_id": b}]})
    assert created.status_code == 201
    fetched = admin.client.get(created.headers["location"], headers=admin.headers)
    assert fetched.status_code == 200 and fetched.json()["inputs"][0]["asset_id"] == a

    upload = admin.client.post("/api/v1/uploads", headers=admin.headers, json={
        "filename": "x.bin", "media_type": "application/octet-stream", "asset_type": "raw_file",
        "size_bytes": 10, "processing_profile": "upload_only"})
    assert admin.client.get(upload.headers["location"], headers=admin.headers).status_code == 200

    tenant = admin.client.post("/api/v1/admin/tenants", headers=admin.headers, json={
        "name": "located", "admin_email": "located@example.com", "admin_password": "another-strong-pass-9"})
    assert admin.client.get(tenant.headers["location"], headers=admin.headers).json()["name"] == "located"


def test_transformations_of_other_tenants_are_not_found(admin, make_tenant) -> None:
    a, b = admin.register("a.bin")["id"], admin.register("b.bin")["id"]
    created = admin.link([a], [b])
    other = make_tenant()
    assert other.client.get(f"/api/v1/transformations/{created['id']}", headers=other.headers).status_code == 404


def test_asset_updates_are_conditional_on_the_entity_tag(admin) -> None:
    asset = admin.register("doc.bin")
    url = f"/api/v1/assets/{asset['id']}"
    read = admin.client.get(url, headers=admin.headers)
    tag = read.headers["etag"]
    assert tag == read.json()["entity_tag"]
    assert admin.client.get(url, headers={**admin.headers, "If-None-Match": tag}).status_code == 304

    first = admin.client.patch(url, headers={**admin.headers, "If-Match": tag}, json={"metadata": {"robot": "a"}})
    assert first.status_code == 200 and first.headers["etag"] != tag
    lost_update = admin.client.patch(url, headers={**admin.headers, "If-Match": tag}, json={"metadata": {"robot": "b"}})
    assert lost_update.status_code == 412 and lost_update.json()["code"] == "stale_entity_tag"
    assert admin.client.get(url, headers=admin.headers).json()["metadata"] == {"robot": "a"}


def test_quota_updates_are_conditional_on_the_entity_tag(admin, make_tenant) -> None:
    tenant = make_tenant()
    url = f"/api/v1/admin/tenants/{tenant.tenant_id}"
    tag = admin.client.get(url, headers=admin.headers).headers["etag"]
    ok = admin.client.patch(f"{url}/quota", headers={**admin.headers, "If-Match": tag}, json={"burst": 77})
    assert ok.status_code == 200
    stale = admin.client.patch(f"{url}/quota", headers={**admin.headers, "If-Match": tag}, json={"burst": 88})
    assert stale.status_code == 412


def test_statistics_have_resource_names_and_old_paths_are_deprecated(admin) -> None:
    assert admin.client.get("/api/v1/asset-statistics", headers=admin.headers).status_code == 200
    assert admin.client.get("/api/v1/pipeline-statistics", headers=admin.headers).status_code == 200
    legacy = admin.client.get("/api/v1/assets/statistics/summary", headers=admin.headers)
    assert legacy.status_code == 200 and legacy.headers["deprecation"] == "true"
    assert "asset-statistics" in legacy.headers["link"]


def test_cancel_reports_whether_it_finished_or_was_accepted(admin) -> None:
    with SessionLocal() as db:
        queued = PipelineExecution(tenant_id=admin.tenant_id, name="q", status="queued", parameters={})
        running = PipelineExecution(tenant_id=admin.tenant_id, name="r", status="running", parameters={})
        db.add_all([queued, running])
        db.commit()
        queued_id, running_id = queued.id, running.id
    immediate = admin.client.post(f"/api/v1/pipeline-executions/{queued_id}/cancel", headers=admin.headers)
    assert immediate.status_code == 200 and immediate.json()["status"] == "cancelled"
    accepted = admin.client.post(f"/api/v1/pipeline-executions/{running_id}/cancel", headers=admin.headers)
    assert accepted.status_code == 202 and accepted.headers["location"].endswith(running_id)
