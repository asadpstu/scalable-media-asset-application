"""Keyset index for sorting assets by size.

Revision ID: 0012_asset_sort_index
Revises: 0011_auth_sessions
"""
from __future__ import annotations

from alembic import op

revision = "0012_asset_sort_index"
down_revision = "0011_auth_sessions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # CONCURRENTLY: no write lock on a large catalogue; it cannot run inside a transaction.
    with op.get_context().autocommit_block():
        op.create_index("ix_assets_tenant_size_id", "assets", ["tenant_id", "size_bytes", "id"],
                        postgresql_concurrently=True, if_not_exists=True)


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index("ix_assets_tenant_size_id", table_name="assets", postgresql_concurrently=True, if_exists=True)
