"""Server-side checksum verification marker.

Revision ID: 0008_checksum_verification
Revises: 0007_database_guards

``checksum_verified_at`` records when the server hashed the stored bytes itself.
Expand-only (nullable, no rewrite). Existing assets whose processing already
downloaded and hashed them are marked verified; others keep NULL and stay as they
are (they were accepted under the previous policy and are not hidden retroactively).
"""
from alembic import op
import sqlalchemy as sa

revision = "0008_checksum_verification"
down_revision = "0007_database_guards"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("assets", sa.Column("checksum_verified_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(
        "UPDATE assets SET checksum_verified_at = updated_at "
        "WHERE checksum_sha256 IS NOT NULL AND metadata->>'verification_strategy' = 'download_and_sha256'"
    )


def downgrade() -> None:
    op.drop_column("assets", "checksum_verified_at")
