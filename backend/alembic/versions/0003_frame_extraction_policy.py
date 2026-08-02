"""Persist frame extraction policy and tenant frame safeguards.

Revision ID: 0003_frame_policy
Revises: 0002_clip_options
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0003_frame_policy"
down_revision = "0002_clip_options"
branch_labels = None
depends_on = None


def _columns(table_name: str) -> set[str]:
    return {column["name"] for column in inspect(op.get_bind()).get_columns(table_name)}


def upgrade() -> None:
    upload_columns = _columns("upload_sessions")
    if "frame_extraction_mode" not in upload_columns:
        op.add_column(
            "upload_sessions",
            sa.Column(
                "frame_extraction_mode",
                sa.String(length=30),
                nullable=False,
                server_default="representative",
            ),
        )
    if "frame_interval_seconds" not in upload_columns:
        op.add_column(
            "upload_sessions",
            sa.Column("frame_interval_seconds", sa.Float(), nullable=True),
        )

    quota_columns = _columns("tenant_quotas")
    if "max_frames_per_pipeline" not in quota_columns:
        op.add_column(
            "tenant_quotas",
            sa.Column(
                "max_frames_per_pipeline",
                sa.Integer(),
                nullable=False,
                server_default="100000",
            ),
        )


def downgrade() -> None:
    quota_columns = _columns("tenant_quotas")
    if "max_frames_per_pipeline" in quota_columns:
        op.drop_column("tenant_quotas", "max_frames_per_pipeline")

    upload_columns = _columns("upload_sessions")
    if "frame_interval_seconds" in upload_columns:
        op.drop_column("upload_sessions", "frame_interval_seconds")
    if "frame_extraction_mode" in upload_columns:
        op.drop_column("upload_sessions", "frame_extraction_mode")
