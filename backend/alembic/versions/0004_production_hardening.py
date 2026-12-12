"""Production hardening (expand phase).

Revision ID: 0004_hardening
Revises: 0003_frame_policy

Adds the lineage closure table, O(1) tenant usage, enforcement state, the
workload-process registry, execution heartbeats, outbox retry bookkeeping,
idempotency fingerprints and upload verification fields; converts queried JSON
columns to JSONB. Purely additive for running code (expand/contract): the old
``tenant_quotas.max_requests_per_minute`` column is dropped later by 0005.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0004_hardening"
down_revision = "0003_frame_policy"
branch_labels = None
depends_on = None

JSONB_COLUMNS = [
    ("transformations", "parameters"),
    ("pipeline_executions", "parameters"),
    ("pipeline_executions", "result_summary"),
    ("processing_jobs", "input_summary"),
    ("processing_jobs", "output_summary"),
    ("processing_jobs", "metrics"),
    ("job_events", "payload"),
    ("idempotency_records", "response_body"),
    ("audit_events", "details"),
    ("outbox_events", "payload"),
]


def _is_pg() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    pg = _is_pg()
    json_type = postgresql.JSONB(astext_type=sa.Text()) if pg else sa.JSON()

    # --- JSON -> JSONB -------------------------------------------------------
    if pg:
        for table, column in JSONB_COLUMNS:
            op.execute(f'ALTER TABLE {table} ALTER COLUMN "{column}" TYPE jsonb USING "{column}"::jsonb')

    # --- tenancy -------------------------------------------------------------
    op.add_column("tenant_quotas", sa.Column("requests_per_second", sa.Integer(), nullable=False, server_default="500"))
    op.add_column("tenant_quotas", sa.Column("burst", sa.Integer(), nullable=False, server_default="1000"))
    op.add_column("tenant_quotas", sa.Column("max_inflight_requests", sa.Integer(), nullable=False, server_default="200"))
    op.add_column("tenant_quotas", sa.Column("max_concurrent_jobs", sa.Integer(), nullable=False, server_default="4"))
    op.execute(
        "UPDATE tenant_quotas SET requests_per_second = GREATEST(1, LEAST(max_requests_per_minute / 60, 100000)), "
        "burst = GREATEST(1, LEAST(max_requests_per_minute / 30, 200000))"
        if pg else
        "UPDATE tenant_quotas SET requests_per_second = MAX(1, MIN(max_requests_per_minute / 60, 100000))"
    )

    op.create_table(
        "tenant_usage",
        sa.Column("tenant_id", sa.String(36), sa.ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("storage_bytes", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.execute(
        "INSERT INTO tenant_usage (tenant_id, storage_bytes, updated_at) "
        "SELECT t.id, COALESCE(SUM(a.size_bytes) FILTER (WHERE a.status <> 'deleted'), 0), now() "
        "FROM tenants t LEFT JOIN assets a ON a.tenant_id = t.id GROUP BY t.id"
        if pg else
        "INSERT INTO tenant_usage (tenant_id, storage_bytes, updated_at) SELECT id, 0, CURRENT_TIMESTAMP FROM tenants"
    )

    op.create_table(
        "tenant_enforcement",
        sa.Column("tenant_id", sa.String(36), sa.ForeignKey("tenants.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("state", sa.String(20), nullable=False, server_default="normal"),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("actor", sa.String(100), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )

    # --- assets --------------------------------------------------------------
    op.add_column("assets", sa.Column("preview_asset_id", sa.String(36), nullable=True))
    op.create_foreign_key(
        "fk_assets_preview_asset", "assets", "assets", ["preview_asset_id"], ["id"], ondelete="SET NULL"
    )

    # --- lineage -------------------------------------------------------------
    op.drop_index("ix_transformation_outputs_asset_transformation", table_name="transformation_outputs")
    # Fails loudly (unique violation) if an asset has two producing transformations.
    op.create_index("uq_transformation_outputs_asset", "transformation_outputs", ["asset_id"], unique=True)

    op.create_table(
        "lineage_closure",
        sa.Column("ancestor_id", sa.String(36), sa.ForeignKey("assets.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("descendant_id", sa.String(36), sa.ForeignKey("assets.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("tenant_id", sa.String(36), sa.ForeignKey("tenants.id"), nullable=False),
        sa.Column("min_depth", sa.Integer(), nullable=False),
    )
    op.create_index("ix_lineage_closure_ancestor_depth", "lineage_closure", ["ancestor_id", "min_depth", "descendant_id"])
    op.create_index("ix_lineage_closure_descendant_depth", "lineage_closure", ["descendant_id", "min_depth", "ancestor_id"])
    if pg:
        # Backfill from existing edges (node-deduplicating recursion: UNION, not UNION ALL).
        op.execute(
            """
            WITH RECURSIVE edges AS (
              SELECT DISTINCT i.asset_id AS parent, o.asset_id AS child, t.tenant_id
              FROM transformation_inputs i
              JOIN transformation_outputs o ON o.transformation_id = i.transformation_id
              JOIN transformations t ON t.id = i.transformation_id
            ), walk(ancestor, descendant, tenant_id, depth) AS (
              SELECT parent, child, tenant_id, 1 FROM edges
              UNION
              SELECT w.ancestor, e.child, w.tenant_id, w.depth + 1
              FROM walk w JOIN edges e ON e.parent = w.descendant
              WHERE w.depth < 256
            )
            INSERT INTO lineage_closure (ancestor_id, descendant_id, tenant_id, min_depth)
            SELECT ancestor, descendant, MIN(tenant_id), MIN(depth) FROM walk GROUP BY ancestor, descendant
            """
        )

    # --- uploads -------------------------------------------------------------
    op.add_column("upload_sessions", sa.Column("declared_size_bytes", sa.BigInteger(), nullable=False, server_default="0"))
    op.add_column("upload_sessions", sa.Column("expected_checksum_sha256", sa.String(64), nullable=True))
    op.add_column("upload_sessions", sa.Column("failure_reason", sa.String(500), nullable=True))
    op.add_column("upload_sessions", sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(
        "UPDATE upload_sessions SET declared_size_bytes = a.size_bytes FROM assets a WHERE a.id = upload_sessions.asset_id"
        if pg else "SELECT 1"
    )
    op.execute(
        "UPDATE upload_sessions SET expires_at = created_at + interval '24 hours' "
        "WHERE status IN ('active','paused','finalizing')" if pg else "SELECT 1"
    )
    op.create_index("ix_uploads_status_expires", "upload_sessions", ["status", "expires_at"])
    op.drop_index("ix_upload_parts_upload_part", table_name="upload_parts")

    # --- pipelines -----------------------------------------------------------
    op.add_column("pipeline_executions", sa.Column("queue", sa.String(50), nullable=False, server_default="media"))
    op.add_column("pipeline_executions", sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("pipeline_executions", sa.Column("error_class", sa.String(30), nullable=True))
    op.add_column("pipeline_executions", sa.Column("worker_host", sa.String(255), nullable=True))
    op.add_column("pipeline_executions", sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_pipeline_status_heartbeat", "pipeline_executions", ["status", "heartbeat_at"])

    op.create_table(
        "workload_processes",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column(
            "execution_id", sa.String(36), sa.ForeignKey("pipeline_executions.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("host", sa.String(255), nullable=False),
        sa.Column("pgid", sa.Integer(), nullable=False),
        sa.Column("command", sa.String(50), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_workload_tenant_host", "workload_processes", ["tenant_id", "host"])

    # --- platform ------------------------------------------------------------
    op.add_column("idempotency_records", sa.Column("request_fingerprint", sa.String(64), nullable=False, server_default=""))
    op.add_column("idempotency_records", sa.Column("state", sa.String(20), nullable=False, server_default="completed"))
    op.add_column("idempotency_records", sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_idempotency_expires", "idempotency_records", ["expires_at"])

    op.add_column("audit_events", sa.Column("actor", sa.String(100), nullable=True))

    op.add_column("outbox_events", sa.Column("status", sa.String(20), nullable=False, server_default="pending"))
    op.add_column("outbox_events", sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"))
    op.add_column(
        "outbox_events",
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.add_column("outbox_events", sa.Column("last_error", sa.Text(), nullable=True))
    op.execute("UPDATE outbox_events SET status = 'published' WHERE published_at IS NOT NULL")
    op.drop_index("ix_outbox_unpublished_created", table_name="outbox_events")
    op.create_index(
        "ix_outbox_pending_due",
        "outbox_events",
        ["next_attempt_at", "created_at"],
        postgresql_where=sa.text("status = 'pending'"),
        sqlite_where=sa.text("status = 'pending'"),
    )
    del json_type


def downgrade() -> None:
    op.drop_index("ix_outbox_pending_due", table_name="outbox_events")
    op.create_index("ix_outbox_unpublished_created", "outbox_events", ["published_at", "created_at"])
    for column in ("last_error", "next_attempt_at", "attempts", "status"):
        op.drop_column("outbox_events", column)
    op.drop_column("audit_events", "actor")
    op.drop_index("ix_idempotency_expires", table_name="idempotency_records")
    for column in ("expires_at", "state", "request_fingerprint"):
        op.drop_column("idempotency_records", column)
    op.drop_index("ix_workload_tenant_host", table_name="workload_processes")
    op.drop_table("workload_processes")
    op.drop_index("ix_pipeline_status_heartbeat", table_name="pipeline_executions")
    for column in ("heartbeat_at", "worker_host", "error_class", "attempts", "queue"):
        op.drop_column("pipeline_executions", column)
    op.create_index("ix_upload_parts_upload_part", "upload_parts", ["upload_id", "part_number"])
    op.drop_index("ix_uploads_status_expires", table_name="upload_sessions")
    for column in ("expires_at", "failure_reason", "expected_checksum_sha256", "declared_size_bytes"):
        op.drop_column("upload_sessions", column)
    op.drop_index("ix_lineage_closure_descendant_depth", table_name="lineage_closure")
    op.drop_index("ix_lineage_closure_ancestor_depth", table_name="lineage_closure")
    op.drop_table("lineage_closure")
    op.drop_index("uq_transformation_outputs_asset", table_name="transformation_outputs")
    op.create_index(
        "ix_transformation_outputs_asset_transformation", "transformation_outputs", ["asset_id", "transformation_id"]
    )
    op.drop_constraint("fk_assets_preview_asset", "assets", type_="foreignkey")
    op.drop_column("assets", "preview_asset_id")
    op.drop_table("tenant_enforcement")
    op.drop_table("tenant_usage")
    for column in ("max_concurrent_jobs", "max_inflight_requests", "burst", "requests_per_second"):
        op.drop_column("tenant_quotas", column)
    if _is_pg():
        for table, column in JSONB_COLUMNS:
            op.execute(f'ALTER TABLE {table} ALTER COLUMN "{column}" TYPE json USING "{column}"::json')
