"""Transformation registration and bidirectional lineage traversal."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Header, Query, status
from fastapi.responses import JSONResponse

from app.api.deps import CurrentPrincipal, Database
from app.core.config import get_settings
from app.infra.cache import get_cache, lineage_key
from app.schemas import LineageAssetPage, LineageGraph, ProblemDetail, TransformationCreate, TransformationOut
from app.services import lineage

router = APIRouter(tags=["Lineage"])


@router.post("/transformations", response_model=TransformationOut, status_code=status.HTTP_201_CREATED,
             summary="Atomically record inputs, parameters and outputs (cycle-checked, closure maintained)",
             responses={404: {"model": ProblemDetail}, 409: {"model": ProblemDetail}})
def create_transformation(request: TransformationCreate, principal: CurrentPrincipal, db: Database,
                          idempotency_key: str | None = Header(default=None, alias="Idempotency-Key", min_length=8, max_length=200)
                          ) -> JSONResponse:
    status_code, body = lineage.register_transformation(db, principal.tenant_id, principal.user_id, request, idempotency_key)
    return JSONResponse(body, status_code=status_code, headers={"Location": f"/api/v1/transformations/{body['id']}"})


@router.get("/transformations/{transformation_id}", response_model=TransformationOut,
            summary="One recorded transformation with its inputs and outputs", responses={404: {"model": ProblemDetail}})
def get_transformation(transformation_id: str, principal: CurrentPrincipal, db: Database) -> TransformationOut:
    return lineage.get_transformation(db, principal.tenant_id, transformation_id)


@router.get("/assets/{asset_id}/ancestors", response_model=LineageAssetPage,
            summary="Upstream assets (closure range scan; keyset-paginated by distance)")
def ancestors(asset_id: str, principal: CurrentPrincipal, db: Database,
              max_depth: int = Query(default=32, ge=1, le=256), limit: int = Query(default=100, ge=1, le=1000),
              cursor: str | None = Query(default=None, max_length=500)) -> LineageAssetPage:
    return lineage.related_page(db, principal.tenant_id, asset_id, "ancestors", max_depth=max_depth, limit=limit, cursor=cursor)


@router.get("/assets/{asset_id}/descendants", response_model=LineageAssetPage,
            summary="Downstream assets (closure range scan; keyset-paginated by distance)")
def descendants(asset_id: str, principal: CurrentPrincipal, db: Database,
                max_depth: int = Query(default=32, ge=1, le=256), limit: int = Query(default=100, ge=1, le=1000),
                cursor: str | None = Query(default=None, max_length=500)) -> LineageAssetPage:
    return lineage.related_page(db, principal.tenant_id, asset_id, "descendants", max_depth=max_depth, limit=limit, cursor=cursor)


@router.get("/assets/{asset_id}/lineage", response_model=LineageGraph,
            summary="Bounded lineage subgraph with transformation edges (for the console graph)")
def lineage_graph(asset_id: str, principal: CurrentPrincipal, db: Database,
                  max_depth: int = Query(default=8, ge=1, le=32),
                  direction: Literal["both", "ancestors", "descendants"] = Query(default="both"),
                  node_limit: int = Query(default=300, ge=10, le=600)) -> LineageGraph:
    cache = get_cache()
    generation = cache.generation(f"lineage:{principal.tenant_id}")
    key = lineage_key(principal.tenant_id, asset_id, f"{direction}:{node_limit}", max_depth, generation)

    def load() -> dict:
        return lineage.graph(db, principal.tenant_id, asset_id, max_depth=max_depth, direction=direction,
                             node_limit=node_limit).model_dump(mode="json")

    return LineageGraph.model_validate(cache.get_or_load(key, load, get_settings().lineage_cache_ttl_seconds))
