"""Transformation lineage: normalized edges plus a transitive closure.

``transformation_inputs``/``transformation_outputs`` are the source of truth
(a transformation may have many inputs and many outputs). ``lineage_closure``
stores every (ancestor, descendant) pair with the shortest distance, maintained
in the same transaction as the edges, so both traversal directions are a
single indexed range scan: the ancestor-descendant duality.
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, JSONType, new_uuid, utc_now


class Transformation(Base):
    __tablename__ = "transformations"
    __table_args__ = (
        Index("ix_transformations_tenant_type", "tenant_id", "transformation_type"),
        Index("ix_transformations_tenant_created", "tenant_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    transformation_type: Mapped[str] = mapped_column(String(100))
    transformation_version: Mapped[str] = mapped_column(String(50))
    parameters: Mapped[dict] = mapped_column(JSONType, default=dict)
    code_version: Mapped[str | None] = mapped_column(String(100), nullable=True)
    container_image: Mapped[str | None] = mapped_column(String(500), nullable=True)
    execution_id: Mapped[str | None] = mapped_column(
        ForeignKey("pipeline_executions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class TransformationInput(Base):
    __tablename__ = "transformation_inputs"
    __table_args__ = (Index("ix_transformation_inputs_asset_transformation", "asset_id", "transformation_id"),)

    transformation_id: Mapped[str] = mapped_column(
        ForeignKey("transformations.id", ondelete="CASCADE"), primary_key=True
    )
    asset_id: Mapped[str] = mapped_column(ForeignKey("assets.id", ondelete="RESTRICT"), primary_key=True)
    input_role: Mapped[str] = mapped_column(String(100), default="source")
    ordinal: Mapped[int] = mapped_column(Integer, default=0)


class TransformationOutput(Base):
    """An immutable derived asset has exactly one producing transformation."""

    __tablename__ = "transformation_outputs"
    __table_args__ = (Index("uq_transformation_outputs_asset", "asset_id", unique=True),)

    transformation_id: Mapped[str] = mapped_column(
        ForeignKey("transformations.id", ondelete="CASCADE"), primary_key=True
    )
    asset_id: Mapped[str] = mapped_column(ForeignKey("assets.id", ondelete="RESTRICT"), primary_key=True)
    output_role: Mapped[str] = mapped_column(String(100), default="output")
    ordinal: Mapped[int] = mapped_column(Integer, default=0)


class LineageClosure(Base):
    __tablename__ = "lineage_closure"
    __table_args__ = (
        Index("ix_lineage_closure_ancestor_depth", "ancestor_id", "min_depth", "descendant_id"),
        Index("ix_lineage_closure_descendant_depth", "descendant_id", "min_depth", "ancestor_id"),
    )

    ancestor_id: Mapped[str] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"), primary_key=True)
    descendant_id: Mapped[str] = mapped_column(ForeignKey("assets.id", ondelete="CASCADE"), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    min_depth: Mapped[int] = mapped_column(Integer, nullable=False)
