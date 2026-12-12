"""Transformation registration and lineage graph schemas."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from .assets import AssetOut


class TransformationAssetRef(BaseModel):
    asset_id: str = Field(min_length=36, max_length=36)
    role: str = Field(default="source", max_length=100)
    ordinal: int = Field(default=0, ge=0)


class TransformationCreate(BaseModel):
    type: str = Field(min_length=1, max_length=100, pattern=r"^[a-z0-9_.-]+$", examples=["resize"])
    version: str = Field(default="1.0.0", max_length=50)
    parameters: dict[str, Any] = Field(default_factory=dict)
    inputs: list[TransformationAssetRef] = Field(min_length=1, max_length=1000)
    outputs: list[TransformationAssetRef] = Field(min_length=1, max_length=10_000)
    code_version: str | None = Field(default=None, max_length=100, examples=["git:8e71d42"])
    container_image: str | None = Field(default=None, max_length=500, examples=["media/resize:1.0.0"])
    execution_id: str | None = None

    @field_validator("inputs", "outputs")
    @classmethod
    def unique_ids(cls, value: list[TransformationAssetRef]) -> list[TransformationAssetRef]:
        ids = [item.asset_id for item in value]
        if len(ids) != len(set(ids)):
            raise ValueError("asset IDs must be unique within inputs and within outputs")
        return value

    @model_validator(mode="after")
    def no_self_edges(self) -> TransformationCreate:
        overlap = {i.asset_id for i in self.inputs} & {o.asset_id for o in self.outputs}
        if overlap:
            raise ValueError("an asset cannot be both an input and an output of one transformation")
        return self


class TransformationOut(BaseModel):
    id: str
    type: str
    version: str
    parameters: dict[str, Any]
    inputs: list[TransformationAssetRef]
    outputs: list[TransformationAssetRef]
    code_version: str | None
    container_image: str | None
    execution_id: str | None
    created_at: datetime
    closure_rows_added: int = 0


class LineageEdge(BaseModel):
    transformation_id: str
    source_asset_id: str
    target_asset_id: str
    transformation_type: str
    transformation_version: str
    parameters: dict[str, Any]
    code_version: str | None = None
    container_image: str | None = None
    created_at: datetime | None = None


class LineageNode(AssetOut):
    depth: int = Field(description="Signed distance from the focus: negative = ancestor, positive = descendant")


class LineageGraph(BaseModel):
    focus_asset_id: str
    direction: str
    nodes: list[LineageNode]
    edges: list[LineageEdge]
    truncated: bool = False
    max_depth: int
    next_cursor: str | None = None


class LineageAssetPage(BaseModel):
    """Flat, paginated ancestors or descendants list (closure-table range scan)."""

    focus_asset_id: str
    direction: str
    items: list[LineageNode]
    next_cursor: str | None = None
    max_depth: int
