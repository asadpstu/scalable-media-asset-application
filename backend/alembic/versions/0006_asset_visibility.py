"""Asset visibility replaces the free-form ``restricted_delivery`` metadata flag.

Revision ID: 0006_asset_visibility
Revises: 0005_contract_rpm

Expand-only: the new column has a server default, so replicas still running the
previous release keep writing valid rows. Delivery policy is security-relevant
and must not live in user-editable metadata, so existing flags are moved into
the column and removed from metadata.
"""
from alembic import op
import sqlalchemy as sa

revision = "0006_asset_visibility"
down_revision = "0005_contract_rpm"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("assets", sa.Column("visibility", sa.String(16), nullable=False, server_default="private"))
    op.create_check_constraint("ck_assets_visibility", "assets", "visibility IN ('private', 'restricted', 'public')")
    op.execute(
        "UPDATE assets SET visibility = 'restricted', metadata = metadata - 'restricted_delivery' "
        "WHERE metadata ? 'restricted_delivery' AND (metadata->>'restricted_delivery') = 'true'"
    )
    op.execute("UPDATE assets SET metadata = metadata - 'restricted_delivery' WHERE metadata ? 'restricted_delivery'")


def downgrade() -> None:
    op.execute(
        "UPDATE assets SET metadata = metadata || '{\"restricted_delivery\": true}'::jsonb WHERE visibility = 'restricted'"
    )
    op.drop_constraint("ck_assets_visibility", "assets", type_="check")
    op.drop_column("assets", "visibility")
