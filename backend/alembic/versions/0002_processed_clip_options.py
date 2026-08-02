"""Persist processed-clip options for uploads and pipeline executions.

Revision ID: 0002_clip_options
Revises: 0001_initial
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0002_clip_options"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def _columns(table_name: str) -> set[str]:
    """Return current column names so the migration also works on fresh installs.

    Revision 0001 builds from current SQLAlchemy metadata. A fresh database may
    therefore already contain these columns before this compatibility revision
    runs, while an existing v2.0.1 database still needs them added.
    """
    return {column["name"] for column in inspect(op.get_bind()).get_columns(table_name)}


def upgrade() -> None:
    upload_columns = _columns("upload_sessions")
    if "processed_clip_mode" not in upload_columns:
        op.add_column(
            "upload_sessions",
            sa.Column(
                "processed_clip_mode",
                sa.String(length=30),
                nullable=False,
                server_default="preview_30s",
            ),
        )

    pipeline_columns = _columns("pipeline_executions")
    if "parameters" not in pipeline_columns:
        op.add_column(
            "pipeline_executions",
            sa.Column("parameters", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        )


def downgrade() -> None:
    pipeline_columns = _columns("pipeline_executions")
    if "parameters" in pipeline_columns:
        op.drop_column("pipeline_executions", "parameters")

    upload_columns = _columns("upload_sessions")
    if "processed_clip_mode" in upload_columns:
        op.drop_column("upload_sessions", "processed_clip_mode")
