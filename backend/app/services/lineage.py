"""Lineage: transformation registration and closure-table traversal.

Storage model
-------------
``transformation_inputs`` / ``transformation_outputs`` hold the direct,
many-to-many edges (source of truth, carry roles and parameters).
``lineage_closure`` holds every reachable (ancestor, descendant) pair with the
shortest distance. It is maintained in the *same transaction* as the edges,
so readers never observe edges without their closure rows.

Both directions are one indexed range scan (the ancestor-descendant duality):

* ancestors(X)   = closure rows WHERE descendant_id = X  (index descendant, depth)
* descendants(X) = closure rows WHERE ancestor_id   = X  (index ancestor, depth)

Writes are serialized per tenant with a transaction-scoped advisory lock so
the cycle check and the closure insert see a consistent graph. Edges never
cross tenants (all endpoints are validated as owned by the caller's tenant).
"""
from __future__ import annotations

import hashlib
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from sqlalchemy import case, func, literal, select, text, tuple_
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Conflict, NotFound, ValidationFailed
from app.core.metrics import LINEAGE_QUERY_LATENCY, LINEAGE_REGISTRATIONS
from app.db.session import is_postgres, set_local_statement_timeout
from app.infra.search import decode_cursor, encode_cursor
from app.models import (
    Asset,
    AssetStatus,
    LineageClosure,
    Transformation,
    TransformationInput,
    TransformationOutput,
)
from app.schemas import LineageAssetPage, LineageEdge, LineageGraph, LineageNode

PREVIEW_TYPE_ORDER = ("thumbnail", "annotated_image", "extracted_frame", "derived_visualization", "crop")
MAX_CLOSURE_PAIRS_PER_WRITE = 2_000_000
GRAPH_NODE_LIMIT = 600


@dataclass(frozen=True)
class EdgeRef:
    asset_id: str
    role: str
    ordinal: int


def _tenant_lock_key(tenant_id: str) -> int:
    raw = hashlib.sha256(f"lineage:{tenant_id}".encode()).digest()[:8]
    return int.from_bytes(raw, "big", signed=True)


def lock_tenant_lineage(db: Session, tenant_id: str) -> None:
    """Serialize lineage writes of one tenant until the transaction ends."""
    if is_postgres(db):
        db.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _tenant_lock_key(tenant_id)})


def would_create_cycle(db: Session, input_ids: Sequence[str], output_ids: Sequence[str]) -> bool:
    """Exact check: an edge p→c closes a cycle iff c already reaches p."""
    if set(input_ids) & set(output_ids):
        return True
    hit = db.scalar(
        select(LineageClosure.ancestor_id)
        .where(LineageClosure.ancestor_id.in_(output_ids), LineageClosure.descendant_id.in_(input_ids))
        .limit(1)
    )
    return hit is not None


def _guard_closure_size(db: Session, inputs: Sequence[str], outputs: Sequence[str]) -> None:
    """Reject a write whose closure expansion (ancestors × descendants) is too large for one transaction.

    Both counts use the closure indexes and are upper bounds (duplicates across
    several inputs are counted twice), so the guard errs on the safe side.
    """
    ancestors = len(inputs) + (db.scalar(select(func.count()).select_from(LineageClosure).where(LineageClosure.descendant_id.in_(inputs))) or 0)
    descendants = len(outputs) + (db.scalar(select(func.count()).select_from(LineageClosure).where(LineageClosure.ancestor_id.in_(outputs))) or 0)
    if ancestors * descendants > MAX_CLOSURE_PAIRS_PER_WRITE:
        raise Conflict("Lineage update is too large for one transaction", code="lineage_too_large")


def add_closure_edges(db: Session, tenant_id: str, input_ids: Sequence[str], output_ids: Sequence[str]) -> int:
    """Insert closure rows for every new edge input→output.

    For each pair (a, d) with a ∈ {inputs} ∪ ancestors(inputs) and
    d ∈ {outputs} ∪ descendants(outputs): depth = depth(a→p) + 1 + depth(c→d);
    an existing row keeps the minimum. Caller must hold the tenant lock.
    """
    inputs, outputs = list(dict.fromkeys(input_ids)), list(dict.fromkeys(output_ids))
    if not inputs or not outputs:
        return 0
    _guard_closure_size(db, inputs, outputs)
    result = db.execute(
        text(
            """
            WITH parents AS (SELECT unnest(CAST(:inputs AS varchar[])) AS id),
                 children AS (SELECT unnest(CAST(:outputs AS varchar[])) AS id),
                 up AS (
                   SELECT id AS ancestor_id, 0 AS depth FROM parents
                   UNION ALL
                   SELECT c.ancestor_id, c.min_depth FROM lineage_closure c JOIN parents p ON c.descendant_id = p.id
                 ),
                 down AS (
                   SELECT id AS descendant_id, 0 AS depth FROM children
                   UNION ALL
                   SELECT c.descendant_id, c.min_depth FROM lineage_closure c JOIN children ch ON c.ancestor_id = ch.id
                 )
            INSERT INTO lineage_closure (ancestor_id, descendant_id, tenant_id, min_depth)
            SELECT up.ancestor_id, down.descendant_id, :tenant_id, MIN(up.depth + 1 + down.depth)
            FROM up CROSS JOIN down
            GROUP BY up.ancestor_id, down.descendant_id
            ON CONFLICT (ancestor_id, descendant_id)
            DO UPDATE SET min_depth = LEAST(lineage_closure.min_depth, EXCLUDED.min_depth)
            """
        ),
        {"inputs": inputs, "outputs": outputs, "tenant_id": tenant_id},
    )
    return int(getattr(result, "rowcount", 0) or 0)


def link(
    db: Session,
    transformation: Transformation,
    inputs: Iterable[EdgeRef],
    outputs: Iterable[EdgeRef],
    *,
    check_cycles: bool = True,
) -> int:
    """Attach input/output edges to ``transformation`` and maintain the closure.

    Idempotent per (transformation, asset): edges that already exist are
    skipped, so retried workers can call it again safely.
    """
    inputs, outputs = list(inputs), list(outputs)
    lock_tenant_lineage(db, transformation.tenant_id)
    existing_in = set(
        db.scalars(select(TransformationInput.asset_id).where(TransformationInput.transformation_id == transformation.id))
    )
    existing_out = set(
        db.scalars(
            select(TransformationOutput.asset_id).where(
                TransformationOutput.transformation_id == transformation.id,
                TransformationOutput.asset_id.in_([o.asset_id for o in outputs]),
            )
        )
    )
    new_inputs = [i for i in inputs if i.asset_id not in existing_in]
    new_outputs = [o for o in outputs if o.asset_id not in existing_out]
    all_inputs = list(existing_in | {i.asset_id for i in inputs})
    if check_cycles and would_create_cycle(db, all_inputs, [o.asset_id for o in new_outputs]):
        raise Conflict("Transformation would create a lineage cycle", code="lineage_cycle")
    if new_outputs:
        produced = db.scalar(
            select(TransformationOutput.asset_id)
            .where(
                TransformationOutput.asset_id.in_([o.asset_id for o in new_outputs]),
                TransformationOutput.transformation_id != transformation.id,
            )
            .limit(1)
        )
        if produced:
            raise Conflict(
                f"Asset {produced} already has a producing transformation (derived assets are immutable)",
                code="output_already_produced",
            )
    for item in new_inputs:
        db.add(TransformationInput(transformation_id=transformation.id, asset_id=item.asset_id, input_role=item.role, ordinal=item.ordinal))
    for item in new_outputs:
        db.add(TransformationOutput(transformation_id=transformation.id, asset_id=item.asset_id, output_role=item.role, ordinal=item.ordinal))
    db.flush()
    added = 0
    if new_outputs:
        added += add_closure_edges(db, transformation.tenant_id, all_inputs, [o.asset_id for o in new_outputs])
    if new_inputs and existing_out:
        added += add_closure_edges(db, transformation.tenant_id, [i.asset_id for i in new_inputs], list(existing_out))
    return added


# --------------------------------------------------------------------------
# Reads
# --------------------------------------------------------------------------
def get_visible_asset(db: Session, tenant_id: str, asset_id: str) -> Asset:
    asset = db.get(Asset, asset_id)
    if asset is None or asset.tenant_id != tenant_id or asset.status == AssetStatus.DELETED.value:
        raise NotFound("Asset not found", code="asset_not_found")
    return asset


def _node(asset: Asset, depth: int) -> LineageNode:
    from app.schemas import AssetOut

    return LineageNode(**AssetOut.model_validate(asset).model_dump(), depth=depth)


def related_page(
    db: Session,
    tenant_id: str,
    asset_id: str,
    direction: str,
    *,
    max_depth: int,
    limit: int,
    cursor: str | None = None,
) -> LineageAssetPage:
    """One page of ancestors or descendants, ordered by (distance, id)."""
    if direction not in {"ancestors", "descendants"}:
        raise ValidationFailed("direction must be ancestors or descendants")
    get_visible_asset(db, tenant_id, asset_id)
    settings = get_settings()
    set_local_statement_timeout(db, settings.db_lineage_statement_timeout_ms)
    focus_col, other_col = (
        (LineageClosure.descendant_id, LineageClosure.ancestor_id)
        if direction == "ancestors"
        else (LineageClosure.ancestor_id, LineageClosure.descendant_id)
    )
    query = (
        select(Asset, LineageClosure.min_depth)
        .join(LineageClosure, other_col == Asset.id)
        .where(
            focus_col == asset_id,
            LineageClosure.tenant_id == tenant_id,
            LineageClosure.min_depth <= max_depth,
            Asset.status != AssetStatus.DELETED.value,
        )
    )
    if cursor:
        depth, last_id = decode_cursor(cursor)
        query = query.where(tuple_(LineageClosure.min_depth, other_col) > tuple_(literal(int(depth)), literal(str(last_id))))
    started = time.perf_counter()
    rows = db.execute(query.order_by(LineageClosure.min_depth, other_col).limit(limit + 1)).all()
    LINEAGE_QUERY_LATENCY.labels(direction).observe(time.perf_counter() - started)
    has_more = len(rows) > limit
    rows = rows[:limit]
    sign = -1 if direction == "ancestors" else 1
    items = [_node(asset, sign * depth) for asset, depth in rows]
    next_cursor = encode_cursor([rows[-1][1], rows[-1][0].id]) if has_more and rows else None
    return LineageAssetPage(focus_asset_id=asset_id, direction=direction, items=items, next_cursor=next_cursor, max_depth=max_depth)


def graph(
    db: Session,
    tenant_id: str,
    asset_id: str,
    *,
    max_depth: int,
    direction: str = "both",
    node_limit: int = GRAPH_NODE_LIMIT,
) -> LineageGraph:
    """Bounded subgraph around a focus asset with enriched transformation edges."""
    focus = get_visible_asset(db, tenant_id, asset_id)
    settings = get_settings()
    set_local_statement_timeout(db, settings.db_lineage_statement_timeout_ms)
    budget = node_limit if direction != "both" else node_limit // 2
    nodes: dict[str, LineageNode] = {focus.id: _node(focus, 0)}
    truncated = False
    started = time.perf_counter()
    for name, focus_col, other_col, sign in (
        ("ancestors", LineageClosure.descendant_id, LineageClosure.ancestor_id, -1),
        ("descendants", LineageClosure.ancestor_id, LineageClosure.descendant_id, 1),
    ):
        if direction not in {"both", name}:
            continue
        rows = db.execute(
            select(Asset, LineageClosure.min_depth)
            .join(LineageClosure, other_col == Asset.id)
            .where(
                focus_col == asset_id,
                LineageClosure.tenant_id == tenant_id,
                LineageClosure.min_depth <= max_depth,
                Asset.status != AssetStatus.DELETED.value,
            )
            .order_by(LineageClosure.min_depth, other_col)
            .limit(budget + 1)
        ).all()
        if len(rows) > budget:
            truncated = True
            rows = rows[:budget]
        for asset, depth in rows:
            nodes[asset.id] = _node(asset, sign * depth)
    LINEAGE_QUERY_LATENCY.labels("graph").observe(time.perf_counter() - started)

    ids = list(nodes)
    edge_rows = db.execute(
        select(
            Transformation.id,
            Transformation.transformation_type,
            Transformation.transformation_version,
            Transformation.parameters,
            Transformation.code_version,
            Transformation.container_image,
            Transformation.created_at,
            TransformationInput.asset_id.label("source_asset_id"),
            TransformationOutput.asset_id.label("target_asset_id"),
        )
        .join(TransformationInput, TransformationInput.transformation_id == Transformation.id)
        .join(TransformationOutput, TransformationOutput.transformation_id == Transformation.id)
        .where(
            Transformation.tenant_id == tenant_id,
            TransformationInput.asset_id.in_(ids),
            TransformationOutput.asset_id.in_(ids),
        )
        .order_by(Transformation.created_at)
    ).all()
    # Only direct edges between rendered nodes along the requested direction(s).
    edges = [
        LineageEdge(
            transformation_id=row.id,
            source_asset_id=row.source_asset_id,
            target_asset_id=row.target_asset_id,
            transformation_type=row.transformation_type,
            transformation_version=row.transformation_version,
            parameters=row.parameters or {},
            code_version=row.code_version,
            container_image=row.container_image,
            created_at=row.created_at,
        )
        for row in edge_rows
    ]
    ordered = sorted(nodes.values(), key=lambda node: (node.depth, node.id))
    return LineageGraph(
        focus_asset_id=asset_id, direction=direction, nodes=ordered, edges=edges, truncated=truncated, max_depth=max_depth
    )


def preferred_preview(db: Session, tenant_id: str, asset: Asset) -> Asset:
    """Best visual preview: denormalized pointer, the image itself, or a descendant."""
    if asset.preview_asset_id:
        preview = db.get(Asset, asset.preview_asset_id)
        if preview is not None and preview.tenant_id == tenant_id and preview.status == AssetStatus.AVAILABLE.value:
            return preview
    if asset.media_type.startswith("image/"):
        return asset
    rank = case({t: i for i, t in enumerate(PREVIEW_TYPE_ORDER)}, value=Asset.asset_type, else_=len(PREVIEW_TYPE_ORDER))
    candidate = db.scalar(
        select(Asset)
        .join(LineageClosure, LineageClosure.descendant_id == Asset.id)
        .where(
            LineageClosure.ancestor_id == asset.id,
            LineageClosure.tenant_id == tenant_id,
            LineageClosure.min_depth <= 5,
            Asset.asset_type.in_(PREVIEW_TYPE_ORDER),
            Asset.status == AssetStatus.AVAILABLE.value,
        )
        .order_by(rank, LineageClosure.min_depth, Asset.id)
        .limit(1)
    )
    return candidate or asset


# --------------------------------------------------------------------------
# Maintenance
# --------------------------------------------------------------------------
def rebuild_closure(db: Session, tenant_id: str) -> int:
    """Recompute a tenant's closure from the edge tables (repair/backfill)."""
    lock_tenant_lineage(db, tenant_id)
    db.query(LineageClosure).filter(LineageClosure.tenant_id == tenant_id).delete(synchronize_session=False)
    if is_postgres(db):
        result = db.execute(
            text(
                """
                WITH RECURSIVE edges AS (
                  SELECT DISTINCT i.asset_id AS parent, o.asset_id AS child
                  FROM transformation_inputs i
                  JOIN transformation_outputs o ON o.transformation_id = i.transformation_id
                  JOIN transformations t ON t.id = i.transformation_id
                  WHERE t.tenant_id = :tenant_id
                ), walk(ancestor, descendant, depth) AS (
                  SELECT parent, child, 1 FROM edges
                  UNION
                  SELECT w.ancestor, e.child, w.depth + 1 FROM walk w JOIN edges e ON e.parent = w.descendant
                  WHERE w.depth < 256
                )
                INSERT INTO lineage_closure (ancestor_id, descendant_id, tenant_id, min_depth)
                SELECT ancestor, descendant, :tenant_id, MIN(depth) FROM walk GROUP BY ancestor, descendant
                """
            ),
            {"tenant_id": tenant_id},
        )
        return int(getattr(result, "rowcount", 0) or 0)
    edges = db.execute(
        select(TransformationInput.asset_id, TransformationOutput.asset_id)
        .join(TransformationOutput, TransformationOutput.transformation_id == TransformationInput.transformation_id)
        .join(Transformation, Transformation.id == TransformationInput.transformation_id)
        .where(Transformation.tenant_id == tenant_id)
    ).all()
    total = 0
    for parent, child in edges:
        total += add_closure_edges(db, tenant_id, [parent], [child])
    return total


def verify_closure(db: Session, tenant_id: str) -> dict[str, int]:
    """Compare stored closure against a recomputation (used by tests and ops)."""
    stored = {
        (a, d): depth
        for a, d, depth in db.execute(
            select(LineageClosure.ancestor_id, LineageClosure.descendant_id, LineageClosure.min_depth).where(
                LineageClosure.tenant_id == tenant_id
            )
        )
    }
    children: dict[str, set[str]] = {}
    for parent, child in db.execute(
        select(TransformationInput.asset_id, TransformationOutput.asset_id)
        .join(TransformationOutput, TransformationOutput.transformation_id == TransformationInput.transformation_id)
        .join(Transformation, Transformation.id == TransformationInput.transformation_id)
        .where(Transformation.tenant_id == tenant_id)
    ):
        children.setdefault(parent, set()).add(child)
    expected: dict[tuple[str, str], int] = {}
    for root in children:
        frontier, seen, depth = {root}, set(), 0
        while frontier:
            depth += 1
            nxt = set()
            for node in frontier:
                for child in children.get(node, ()):
                    if (root, child) not in expected:
                        expected[(root, child)] = depth
                    if child not in seen:
                        seen.add(child)
                        nxt.add(child)
            frontier = nxt
    missing = sum(1 for key in expected if key not in stored)
    extra = sum(1 for key in stored if key not in expected)
    wrong_depth = sum(1 for key, depth in expected.items() if key in stored and stored[key] != depth)
    return {"expected": len(expected), "stored": len(stored), "missing": missing, "extra": extra, "wrong_depth": wrong_depth}


__all__ = [
    "EdgeRef", "add_closure_edges", "get_visible_asset", "graph", "link", "lock_tenant_lineage",
    "preferred_preview", "rebuild_closure", "related_page", "verify_closure", "would_create_cycle",
]


# --------------------------------------------------------------------------
# API registration
# --------------------------------------------------------------------------
def register_transformation(
    db: Session, tenant_id: str, actor_user_id: str, request, idempotency_key: str | None
) -> tuple[int, dict]:
    """Atomically record a transformation, its edges and closure rows.

    All referenced assets must belong to the caller's tenant (404 otherwise, no
    existence leak). The cycle check and inserts run under the tenant lineage
    lock in one transaction, so concurrent registrations cannot create a cycle.
    """
    from app.schemas import TransformationOut

    from .events import audit, invalidate_assets, outbox
    from .idempotency import IdempotencyGuard

    guard = IdempotencyGuard(db, tenant_id, "POST:/transformations", idempotency_key, request.model_dump(mode="json"))
    replay = guard.begin()
    if replay:
        return replay.status_code, replay.body
    ids = list(dict.fromkeys([i.asset_id for i in request.inputs] + [o.asset_id for o in request.outputs]))
    found = set(
        db.scalars(
            select(Asset.id).where(
                Asset.id.in_(ids), Asset.tenant_id == tenant_id, Asset.status != AssetStatus.DELETED.value
            )
        )
    )
    if len(found) != len(ids):
        raise NotFound("One or more assets were not found", code="asset_not_found")
    transformation = Transformation(
        tenant_id=tenant_id,
        transformation_type=request.type,
        transformation_version=request.version,
        parameters=request.parameters,
        code_version=request.code_version,
        container_image=request.container_image,
        execution_id=request.execution_id,
    )
    db.add(transformation)
    db.flush()
    try:
        added = link(
            db,
            transformation,
            [EdgeRef(i.asset_id, i.role, i.ordinal) for i in request.inputs],
            [EdgeRef(o.asset_id, o.role, o.ordinal) for o in request.outputs],
        )
    except Conflict:
        LINEAGE_REGISTRATIONS.labels("rejected").inc()
        raise
    audit(db, tenant_id=tenant_id, actor_user_id=actor_user_id, action="transformation.create",
          resource_type="transformation", resource_id=transformation.id)
    outbox(db, tenant_id, "transformation", transformation.id, "transformation.registered",
           {"input_ids": [i.asset_id for i in request.inputs], "output_ids": [o.asset_id for o in request.outputs]})
    body = TransformationOut(
        id=transformation.id,
        type=transformation.transformation_type,
        version=transformation.transformation_version,
        parameters=transformation.parameters,
        inputs=request.inputs,
        outputs=request.outputs,
        code_version=transformation.code_version,
        container_image=transformation.container_image,
        execution_id=transformation.execution_id,
        created_at=transformation.created_at,
        closure_rows_added=added,
    ).model_dump(mode="json")
    guard.complete(201, body)
    db.commit()
    LINEAGE_REGISTRATIONS.labels("accepted").inc()
    invalidate_assets(tenant_id, ids, lineage_changed=True)
    return 201, body


def get_transformation(db: Session, tenant_id: str, transformation_id: str):
    """Read back a recorded transformation (the target of the creation's Location header)."""
    from app.schemas import TransformationAssetRef, TransformationOut

    row = db.get(Transformation, transformation_id)
    if row is None or row.tenant_id != tenant_id:
        raise NotFound("Transformation not found", code="transformation_not_found")
    inputs = db.scalars(select(TransformationInput).where(TransformationInput.transformation_id == row.id)
                        .order_by(TransformationInput.ordinal, TransformationInput.asset_id))
    outputs = db.scalars(select(TransformationOutput).where(TransformationOutput.transformation_id == row.id)
                         .order_by(TransformationOutput.ordinal, TransformationOutput.asset_id))
    return TransformationOut(
        id=row.id, type=row.transformation_type, version=row.transformation_version, parameters=row.parameters,
        inputs=[TransformationAssetRef(asset_id=i.asset_id, role=i.input_role, ordinal=i.ordinal) for i in inputs],
        outputs=[TransformationAssetRef(asset_id=o.asset_id, role=o.output_role, ordinal=o.ordinal) for o in outputs],
        code_version=row.code_version, container_image=row.container_image, execution_id=row.execution_id,
        created_at=row.created_at,
    )
