"""Explicit integrity outcome per asset.

Revision ID: 0010_asset_integrity_status
Revises: 0009_tenant_worker_slots

``integrity_status`` distinguishes outcomes that ``checksum_verified_at`` alone
cannot: ``verified`` (stored bytes hashed and matched an expected checksum, or the
server produced the bytes), ``baselined`` (hashed, but no expected checksum
existed, so the digest is a baseline rather than proof of earlier integrity),
``mismatch`` / ``missing`` / ``foreign_key`` (quarantined, manual investigation).
NULL means not yet checked; the legacy verifier works through those rows.

Existing rows with ``checksum_verified_at`` become ``baselined``: whether a
declared checksum was compared at the time was not recorded, so the weaker claim
is the honest one. Expand-only; the partial index keeps the verifier's scan cheap.
"""
from alembic import op
import sqlalchemy as sa

revision = "0010_asset_integrity_status"
down_revision = "0009_tenant_worker_slots"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("assets", sa.Column("integrity_status", sa.String(16), nullable=True))
    op.create_check_constraint(
        "ck_assets_integrity_status", "assets",
        "integrity_status IS NULL OR integrity_status IN ('verified','baselined','mismatch','missing','foreign_key')",
    )
    op.execute("UPDATE assets SET integrity_status = 'baselined' WHERE checksum_verified_at IS NOT NULL")
    op.create_index("ix_assets_integrity_unchecked", "assets", ["id"],
                    postgresql_where=sa.text("integrity_status IS NULL AND status <> 'deleted'"))


def downgrade() -> None:
    op.drop_index("ix_assets_integrity_unchecked", table_name="assets")
    op.drop_constraint("ck_assets_integrity_status", "assets", type_="check")
    op.drop_column("assets", "integrity_status")
