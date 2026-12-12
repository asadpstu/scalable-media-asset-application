"""Schema-level regression tests for startup-critical SQLAlchemy metadata."""
from collections import Counter

from app import models  # noqa: F401
from app.db import Base


def test_index_names_are_unique_within_postgres_schema() -> None:
    """Prevent duplicate index names, which make the initial migration fail."""
    names = [
        index.name
        for table in Base.metadata.sorted_tables
        for index in table.indexes
        if index.name is not None
    ]
    duplicates = sorted(name for name, count in Counter(names).items() if count > 1)
    assert duplicates == [], f"Duplicate SQLAlchemy index names: {duplicates}"


def test_all_foreign_key_targets_exist() -> None:
    """Ensure every declared foreign key resolves before Alembic runs."""
    known_tables = set(Base.metadata.tables)
    unresolved: list[str] = []
    for table in Base.metadata.sorted_tables:
        for foreign_key in table.foreign_keys:
            target_table = foreign_key.target_fullname.rsplit(".", 1)[0]
            if target_table not in known_tables:
                unresolved.append(foreign_key.target_fullname)
    assert unresolved == [], f"Unresolved foreign keys: {unresolved}"


def test_frame_policy_columns_and_quota_exist() -> None:
    upload = Base.metadata.tables["upload_sessions"]
    quota = Base.metadata.tables["tenant_quotas"]
    assert "frame_extraction_mode" in upload.c
    assert "frame_interval_seconds" in upload.c
    assert "max_frames_per_pipeline" in quota.c


def test_lineage_closure_supports_both_traversal_directions() -> None:
    closure = Base.metadata.tables["lineage_closure"]
    indexed = {tuple(c.name for c in index.columns) for index in closure.indexes}
    assert ("ancestor_id", "min_depth", "descendant_id") in indexed
    assert ("descendant_id", "min_depth", "ancestor_id") in indexed
    outputs = Base.metadata.tables["transformation_outputs"]
    assert any(index.unique and [c.name for c in index.columns] == ["asset_id"] for index in outputs.indexes)
