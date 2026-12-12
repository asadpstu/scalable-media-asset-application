"""Closure-table lineage: correctness, duality, cycles, concurrency, isolation."""
from __future__ import annotations

import random
import threading

from app.db.session import SessionLocal
from app.services import lineage


def _ids(page: dict) -> list[str]:
    return [item["id"] for item in page["items"]]


def test_chain_and_diamond_traverse_in_both_directions(admin) -> None:
    a, b, c, d = (admin.register(f"{n}.bin")["id"] for n in "abcd")
    admin.link([a], [b])
    admin.link([a], [c])
    admin.link([b, c], [d])  # diamond: d has two parents
    anc = admin.client.get(f"/api/v1/assets/{d}/ancestors", headers=admin.headers).json()
    depths = {item["id"]: item["depth"] for item in anc["items"]}
    assert depths == {b: -1, c: -1, a: -2}
    desc = admin.client.get(f"/api/v1/assets/{a}/descendants", headers=admin.headers).json()
    assert {item["id"]: item["depth"] for item in desc["items"]} == {b: 1, c: 1, d: 2}
    limited = admin.client.get(f"/api/v1/assets/{a}/descendants?max_depth=1", headers=admin.headers).json()
    assert set(_ids(limited)) == {b, c}
    graph = admin.client.get(f"/api/v1/assets/{b}/lineage", headers=admin.headers).json()
    assert {n["id"] for n in graph["nodes"]} == {a, b, d}
    assert {(e["source_asset_id"], e["target_asset_id"]) for e in graph["edges"]} >= {(a, b), (b, d)}


def test_keyset_pagination_over_descendants(admin) -> None:
    root = admin.register("root.bin")["id"]
    children = [admin.register(f"c{i}.bin")["id"] for i in range(7)]
    admin.link([root], children, type_="extract_frames")
    seen: list[str] = []
    url = f"/api/v1/assets/{root}/descendants?limit=3"
    page = admin.client.get(url, headers=admin.headers).json()
    seen += _ids(page)
    while page["next_cursor"]:
        page = admin.client.get(f"{url}&cursor={page['next_cursor']}", headers=admin.headers).json()
        seen += _ids(page)
    assert sorted(seen) == sorted(children) and len(seen) == len(set(seen))


def test_cycles_and_reproduced_outputs_are_rejected(admin) -> None:
    a, b, c = (admin.register(f"{n}.bin")["id"] for n in "abc")
    admin.link([a], [b])
    admin.link([b], [c])
    cycle = admin.client.post("/api/v1/transformations", headers=admin.headers,
                              json={"type": "loop", "inputs": [{"asset_id": c}], "outputs": [{"asset_id": a}]})
    assert cycle.status_code == 409 and cycle.json()["code"] == "lineage_cycle"
    twice = admin.client.post("/api/v1/transformations", headers=admin.headers,
                              json={"type": "again", "inputs": [{"asset_id": a}], "outputs": [{"asset_id": c}]})
    assert twice.status_code == 409 and twice.json()["code"] == "output_already_produced"
    self_edge = admin.client.post("/api/v1/transformations", headers=admin.headers,
                                  json={"type": "self", "inputs": [{"asset_id": a}], "outputs": [{"asset_id": a}]})
    assert self_edge.status_code == 422


def test_lineage_never_crosses_tenants(admin, make_tenant) -> None:
    other = make_tenant()
    mine = admin.register("mine.bin")["id"]
    theirs = other.register("theirs.bin")["id"]
    response = admin.client.post("/api/v1/transformations", headers=admin.headers,
                                 json={"type": "steal", "inputs": [{"asset_id": theirs}], "outputs": [{"asset_id": mine}]})
    assert response.status_code == 404
    assert other.client.get(f"/api/v1/assets/{mine}/ancestors", headers=other.headers).status_code == 404


def test_concurrent_opposite_edges_cannot_form_a_cycle(admin) -> None:
    """Two writers race to add x→y and y→x; the tenant lock admits only one."""
    for _ in range(5):
        x, y = admin.register("x.bin")["id"], admin.register("y.bin")["id"]
        results: list[int] = []

        def write(src: str, dst: str) -> None:
            response = admin.client.post("/api/v1/transformations", headers=admin.headers,
                                         json={"type": "race", "inputs": [{"asset_id": src}], "outputs": [{"asset_id": dst}]})
            results.append(response.status_code)

        threads = [threading.Thread(target=write, args=pair) for pair in ((x, y), (y, x))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert sorted(results) == [201, 409]


def test_closure_matches_recomputation_for_random_dags(admin) -> None:
    """Property check: incremental closure == closure recomputed from edges."""
    rng = random.Random(7)
    nodes = [admin.register(f"n{i}.bin")["id"] for i in range(25)]
    produced: set[str] = set()
    for _ in range(30):
        child_index = rng.randrange(1, len(nodes))
        child = nodes[child_index]
        if child in produced:
            continue
        parents = rng.sample(nodes[:child_index], k=min(child_index, rng.randint(1, 3)))  # topological order ⇒ DAG
        admin.link(parents, [child])
        produced.add(child)
    with SessionLocal() as db:
        report = lineage.verify_closure(db, admin.tenant_id)
    assert report["missing"] == report["extra"] == report["wrong_depth"] == 0, report
    with SessionLocal() as db:
        lineage.rebuild_closure(db, admin.tenant_id)
        db.commit()
        assert lineage.verify_closure(db, admin.tenant_id)["stored"] == report["stored"]
