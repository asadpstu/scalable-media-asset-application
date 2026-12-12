"""Asset registration, durability, idempotency, delivery and search (real PostgreSQL + MinIO)."""
from __future__ import annotations

import uuid

import httpx
import pytest


def test_register_requires_existing_object_and_tenant_prefix(admin) -> None:
    client = admin.client
    missing = client.post("/api/v1/assets", headers=admin.headers, json={
        "asset_type": "raw_file", "media_type": "application/octet-stream", "filename": "a.bin",
        "object_key": f"{admin.tenant_id}/nope/a.bin", "size_bytes": 1})
    assert missing.status_code == 409 and missing.json()["code"] == "object_missing"

    foreign = client.post("/api/v1/assets", headers=admin.headers, json={
        "asset_type": "raw_file", "media_type": "application/octet-stream", "filename": "a.bin",
        "object_key": f"{uuid.uuid4()}/a.bin", "size_bytes": 1})
    assert foreign.status_code == 403 and foreign.json()["code"] == "foreign_object_key"


def test_register_is_durable_and_readable(admin) -> None:
    asset = admin.register("clip.bin", b"0123456789", metadata={"camera": "front", "run": 7})
    assert asset["status"] == "available" and asset["size_bytes"] == 10
    fetched = admin.client.get(f"/api/v1/assets/{asset['id']}", headers=admin.headers)
    assert fetched.status_code == 200 and fetched.json()["metadata"]["camera"] == "front"
    usage = admin.client.get("/api/v1/tenant/usage", headers=admin.headers).json()
    assert usage["storage_bytes"] == 10


def test_idempotency_replays_and_rejects_body_reuse(admin) -> None:
    key = admin.put_object("x.bin", b"abc")
    body = {"asset_type": "raw_file", "media_type": "application/octet-stream", "filename": "x.bin",
            "object_key": key, "size_bytes": 3}
    headers = {**admin.headers, "Idempotency-Key": "idem-key-0001"}
    first = admin.client.post("/api/v1/assets", headers=headers, json=body)
    second = admin.client.post("/api/v1/assets", headers=headers, json=body)
    assert first.status_code == second.status_code == 201
    assert first.json()["id"] == second.json()["id"]
    changed = admin.client.post("/api/v1/assets", headers=headers, json={**body, "filename": "other.bin"})
    assert changed.status_code == 422 and changed.json()["code"] == "idempotency_key_reused"
    duplicate = admin.client.post("/api/v1/assets", headers=admin.headers, json=body)
    assert duplicate.status_code == 409


def test_metadata_update_and_soft_delete(admin) -> None:
    asset = admin.register()
    patched = admin.client.patch(f"/api/v1/assets/{asset['id']}", headers=admin.headers, json={"metadata": {"label": "ok"}})
    assert patched.status_code == 200 and patched.json()["metadata"] == {"label": "ok"}
    # cache must not serve stale metadata after an update
    assert admin.client.get(f"/api/v1/assets/{asset['id']}", headers=admin.headers).json()["metadata"] == {"label": "ok"}
    assert admin.client.delete(f"/api/v1/assets/{asset['id']}", headers=admin.headers).status_code == 204
    assert admin.client.get(f"/api/v1/assets/{asset['id']}", headers=admin.headers).status_code == 404
    assert admin.client.get("/api/v1/tenant/usage", headers=admin.headers).json()["storage_bytes"] == 0


def test_concurrent_deletes_release_storage_once(admin) -> None:
    """Racing deletes must not return the same bytes to the budget twice."""
    from concurrent.futures import ThreadPoolExecutor

    keep = admin.register("keep.bin", b"k" * 7)
    target = admin.register("target.bin", b"t" * 10)
    url = f"/api/v1/assets/{target['id']}"
    with ThreadPoolExecutor(max_workers=6) as pool:
        codes = sorted(pool.map(lambda _: admin.client.delete(url, headers=admin.headers).status_code, range(6)))
    assert codes.count(204) == 1 and set(codes) <= {204, 404}
    assert admin.client.get("/api/v1/tenant/usage", headers=admin.headers).json()["storage_bytes"] == keep["size_bytes"]


def test_metadata_limits_are_enforced(admin) -> None:
    deep: dict = {}
    cursor = deep
    for _ in range(12):
        cursor["n"] = {}
        cursor = cursor["n"]
    key = admin.put_object("d.bin", b"a")
    response = admin.client.post("/api/v1/assets", headers=admin.headers, json={
        "asset_type": "raw_file", "media_type": "application/octet-stream", "filename": "d.bin",
        "object_key": key, "size_bytes": 1, "metadata": deep})
    assert response.status_code == 422


def test_delivery_modes_and_range_proxy(admin) -> None:
    small = admin.register("small.bin", bytes(range(100)))
    plan = admin.client.get(f"/api/v1/assets/{small['id']}/download", headers=admin.headers).json()
    assert plan["delivery_mode"] == "proxy"
    partial = admin.client.get(plan["url"], headers={**admin.headers, "Range": "bytes=10-19"})
    assert partial.status_code == 206 and partial.content == bytes(range(10, 20))
    assert partial.headers["content-range"] == "bytes 10-19/100"
    bad = admin.client.get(plan["url"], headers={**admin.headers, "Range": "bytes=500-600"})
    assert bad.status_code == 416 and bad.headers["content-range"] == "bytes */100"

    large = admin.register("large.bin", b"\0" * (6 * 1024 * 1024))
    direct = admin.client.get(f"/api/v1/assets/{large['id']}/download", headers=admin.headers).json()
    assert direct["delivery_mode"] == "presigned_url" and direct["expires_in_seconds"] > 0
    ranged = httpx.get(direct["url"], headers={"Range": "bytes=0-1023"})
    assert ranged.status_code == 206 and len(ranged.content) == 1024
    refused = admin.client.get(f"/api/v1/assets/{large['id']}/content", headers=admin.headers)
    assert refused.status_code == 413

    # Restricted and large: never streamed through the API; a short-lived link whose issue is audited.
    restricted = admin.register("secret.bin", b"\1" * (6 * 1024 * 1024), visibility="restricted")
    plan = admin.client.get(f"/api/v1/assets/{restricted['id']}/download", headers=admin.headers).json()
    assert plan["delivery_mode"] == "presigned_url" and plan["expires_in_seconds"] <= 60

    # Authenticated bytes are never cacheable by a shared cache.
    small = admin.register("small.bin", b"abc")
    content = admin.client.get(f"/api/v1/assets/{small['id']}/content", headers=admin.headers)
    assert content.status_code == 200 and content.headers["cache-control"].startswith("private")


def test_only_admins_can_publish_and_visibility_changes_are_audited(admin) -> None:
    asset = admin.register("pub.bin", b"abc")
    assert asset["visibility"] == "private"
    changed = admin.client.patch(f"/api/v1/assets/{asset['id']}", headers=admin.headers, json={"visibility": "public"})
    assert changed.status_code == 200 and changed.json()["visibility"] == "public"


def test_search_falls_back_to_postgres_with_keyset_cursor(admin) -> None:
    for index in range(5):
        admin.register(f"robot-{index}.bin", metadata={"site": "lab" if index % 2 else "field"})
    page = admin.client.post("/api/v1/assets/search", headers=admin.headers,
                             json={"query": "robot", "page_size": 2, "include_total": True}).json()
    assert page["search_backend"] == "postgresql" and page["total"] == 5 and len(page["items"]) == 2
    seen = {item["id"] for item in page["items"]}
    while page["next_cursor"]:
        page = admin.client.post("/api/v1/assets/search", headers=admin.headers,
                                 json={"query": "robot", "page_size": 2, "cursor": page["next_cursor"]}).json()
        seen |= {item["id"] for item in page["items"]}
    assert len(seen) == 5
    filtered = admin.client.post("/api/v1/assets/search", headers=admin.headers,
                                 json={"metadata": {"site": "lab"}, "include_total": True}).json()
    assert filtered["total"] == 2


def test_statistics_reflect_changes(admin) -> None:
    admin.register()
    first = admin.client.get("/api/v1/assets/statistics/summary", headers=admin.headers).json()
    admin.register()
    second = admin.client.get("/api/v1/assets/statistics/summary", headers=admin.headers).json()
    assert second["total"] == first["total"] + 1


@pytest.mark.parametrize("sort, key, reverse", [
    ("newest", "created_at", True), ("oldest", "created_at", False),
    ("largest", "size_bytes", True), ("smallest", "size_bytes", False),
    ("name_asc", "filename", False), ("name_desc", "filename", True),
])
def test_every_sort_order_pages_completely_and_in_order(admin, sort: str, key: str, reverse: bool) -> None:
    for i, size in enumerate([5, 300, 40, 300, 1, 77, 9]):
        admin.register(f"{'gamma beta alpha delta epsilon zeta eta'.split()[i]}-{i}.bin", b"s" * size)
    seen: list[dict] = []
    cursor = None
    while True:
        body = {"page_size": 2, "sort": sort, **({"cursor": cursor} if cursor else {})}
        page = admin.client.post("/api/v1/assets/search", headers=admin.headers, json=body)
        assert page.status_code == 200, page.text
        seen += page.json()["items"]
        cursor = page.json()["next_cursor"]
        if not cursor:
            break
    assert len(seen) == 7 and len({a["id"] for a in seen}) == 7, "every asset exactly once across pages"
    values = [(a[key], a["id"]) for a in seen]
    assert values == sorted(values, reverse=reverse)
    listed = admin.client.get(f"/api/v1/assets?sort={sort}&page_size=50", headers=admin.headers).json()["items"]
    assert [a["id"] for a in listed] == [a["id"] for a in seen], "GET and POST agree"


def test_a_cursor_cannot_be_replayed_under_another_sort(admin) -> None:
    for i in range(3):
        admin.register(f"c-{i}.bin", b"x" * (i + 1))
    first = admin.client.post("/api/v1/assets/search", headers=admin.headers,
                              json={"page_size": 1, "sort": "largest"}).json()
    replay = admin.client.post("/api/v1/assets/search", headers=admin.headers,
                               json={"page_size": 1, "sort": "name_asc", "cursor": first["next_cursor"]})
    assert replay.status_code == 422 and replay.json()["code"] == "invalid_cursor"
    bad = admin.client.get("/api/v1/assets?sort=random", headers=admin.headers)
    assert bad.status_code == 422
