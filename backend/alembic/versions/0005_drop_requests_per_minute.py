"""Contract phase: drop the per-minute request limit replaced by token buckets.

Revision ID: 0005_contract_rpm
Revises: 0004_hardening

Deploy only after every running replica uses ``requests_per_second``/``burst``
(i.e. after the release containing 0004 is fully rolled out).
"""
from alembic import op
import sqlalchemy as sa

revision = "0005_contract_rpm"
down_revision = "0004_hardening"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("tenant_quotas", "max_requests_per_minute")


def downgrade() -> None:
    op.add_column(
        "tenant_quotas",
        sa.Column("max_requests_per_minute", sa.Integer(), nullable=False, server_default="60000"),
    )
    op.execute("UPDATE tenant_quotas SET max_requests_per_minute = requests_per_second * 60")
