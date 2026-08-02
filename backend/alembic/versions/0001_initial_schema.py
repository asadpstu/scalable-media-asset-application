"""Create the initial durable asset, lineage, upload, and pipeline schema.

Revision ID: 0001_initial
Revises: None
"""
from collections import Counter

from alembic import op

from app import models  # noqa: F401
from app.db import Base

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def _validate_schema_identifiers() -> None:
    """Fail before DDL when SQLAlchemy metadata contains duplicate index names.

    PostgreSQL index names are schema-wide. SQLAlchemy may generate an index
    automatically for ``index=True``, so an explicitly named composite index
    must never reuse that generated name.
    """
    names = [
        index.name
        for table in Base.metadata.sorted_tables
        for index in table.indexes
        if index.name is not None
    ]
    duplicates = sorted(name for name, count in Counter(names).items() if count > 1)
    if duplicates:
        joined = ", ".join(duplicates)
        raise RuntimeError(f"Duplicate SQLAlchemy index names: {joined}")


def upgrade() -> None:
    """Create all source-of-truth tables and indexes transactionally."""
    _validate_schema_identifiers()
    Base.metadata.create_all(bind=op.get_bind(), checkfirst=True)


def downgrade() -> None:
    """Drop all application tables in dependency-safe reverse order."""
    Base.metadata.drop_all(bind=op.get_bind(), checkfirst=True)
