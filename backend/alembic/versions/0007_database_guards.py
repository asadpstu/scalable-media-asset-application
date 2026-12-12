"""Statement, lock and idle-transaction timeouts as database defaults.

Revision ID: 0007_database_guards
Revises: 0006_asset_visibility

The API reaches PostgreSQL through PgBouncer in transaction mode, which cannot
forward per-connection startup options. Setting the same guards on the database
makes them hold for every connection, pooled or direct; a session can still
lower or raise them (workers and migrations do).
"""
from alembic import op

from app.core.config import get_settings

revision = "0007_database_guards"
down_revision = "0006_asset_visibility"
branch_labels = None
depends_on = None

GUARDS = ("statement_timeout", "lock_timeout", "idle_in_transaction_session_timeout")


def _alter(clause: str) -> None:
    op.execute(f"DO $$ BEGIN EXECUTE format('ALTER DATABASE %I {clause}', current_database()); END $$")


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    settings = get_settings()
    _alter(f"SET statement_timeout = {int(settings.db_statement_timeout_ms)}")
    _alter("SET lock_timeout = 3000")
    _alter("SET idle_in_transaction_session_timeout = 30000")


def downgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return
    for guard in GUARDS:
        _alter(f"RESET {guard}")
