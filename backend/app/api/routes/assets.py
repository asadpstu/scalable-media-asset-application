"""Asset catalog: register, read, update, delete, search, statistics, delivery."""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Header, Query, Response, status
from fastapi.responses import JSONResponse, StreamingResponse

from app.api.deps import CurrentPrincipal, Database
from app.core.http import entity_tag, not_modified
from app.infra.search import get_search
from app.schemas import (
    AssetCreate,
    AssetOut,
    AssetSearchRequest,
    AssetSearchResponse,
    AssetSort,
    AssetStatistics,
    AssetUpdate,
    DeliveryResponse,
    PreviewResponse,
    ProblemDetail,
)
from app.services import assets

router = APIRouter(prefix="/assets", tags=["Assets"])
statistics_router = APIRouter(tags=["Assets"])
IdempotencyKey = Header(default=None, alias="Idempotency-Key", min_length=8, max_length=200)
IfMatch = Header(default=None, alias="If-Match", max_length=500,
                 description="Entity tag from a previous read; the update fails with 412 if the asset changed since")
IfNoneMatch = Header(default=None, alias="If-None-Match", max_length=500)


@router.get("", response_model=AssetSearchResponse,
            summary="List assets (filters as query parameters, cursor pagination)",
            description="Collection read. For metadata filters or long filter lists use `POST /assets/search`.")
def list_assets(principal: CurrentPrincipal, db: Database,
                q: str | None = Query(default=None, max_length=200, description="Text in file name or storage key"),
                asset_type: list[str] = Query(default=[], max_length=20),
                status_filter: list[str] = Query(default=[], alias="status", max_length=10),
                media_type: list[str] = Query(default=[], max_length=20),
                created_after: datetime | None = None, created_before: datetime | None = None,
                page_size: int = Query(default=50, ge=1, le=200),
                cursor: str | None = Query(default=None, max_length=500),
                sort: AssetSort = Query(default="newest", description="Result order")) -> AssetSearchResponse:
    request = AssetSearchRequest(query=q, asset_types=asset_type, statuses=status_filter, media_types=media_type,
                                 created_after=created_after, created_before=created_before,
                                 page_size=page_size, cursor=cursor, sort=sort)
    return get_search().search(db, principal.tenant_id, request)


@router.post("", response_model=AssetOut, status_code=status.HTTP_201_CREATED,
             summary="Durably register an existing S3 object (success only after commit)",
             responses={409: {"model": ProblemDetail}, 429: {"model": ProblemDetail}})
def register_asset(request: AssetCreate, principal: CurrentPrincipal, db: Database,
                   idempotency_key: str | None = IdempotencyKey) -> JSONResponse:
    status_code, body = assets.register_asset(db, principal, request, idempotency_key)
    return JSONResponse(body, status_code=status_code, headers={"Location": f"/api/v1/assets/{body['id']}"})


@router.post("/search", response_model=AssetSearchResponse,
             summary="Search text, type, status, media type, time range and metadata (cursor pagination)")
def search_assets(request: AssetSearchRequest, principal: CurrentPrincipal, db: Database) -> AssetSearchResponse:
    return get_search().search(db, principal.tenant_id, request)


@statistics_router.get("/asset-statistics", response_model=AssetStatistics, summary="Tenant catalog composition (cached)")
def statistics(principal: CurrentPrincipal, db: Database) -> AssetStatistics:
    return assets.statistics(db, principal)


@router.get("/statistics/summary", response_model=AssetStatistics, deprecated=True,
            summary="Deprecated alias of GET /asset-statistics")
def statistics_legacy(principal: CurrentPrincipal, db: Database, response: Response) -> AssetStatistics:
    response.headers["Deprecation"] = "true"
    response.headers["Link"] = '</api/v1/asset-statistics>; rel="successor-version"'
    return assets.statistics(db, principal)


@router.get("/{asset_id}", response_model=AssetOut, summary="Fetch one asset by UUID (multi-tier cached)",
            responses={304: {"description": "Not modified (If-None-Match matched the current ETag)"}})
def get_asset(asset_id: str, principal: CurrentPrincipal, db: Database, response: Response,
              if_none_match: str | None = IfNoneMatch) -> AssetOut | Response:
    asset = assets.get_asset_cached(db, principal, asset_id)
    tag = asset.entity_tag
    if not_modified(if_none_match, tag):
        return Response(status_code=status.HTTP_304_NOT_MODIFIED, headers={"ETag": tag})
    response.headers["ETag"] = tag
    return asset


@router.patch("/{asset_id}", response_model=AssetOut, summary="Update mutable metadata (content is immutable)",
              responses={412: {"model": ProblemDetail, "description": "If-Match did not match: re-read and retry"}})
def update_asset(asset_id: str, request: AssetUpdate, principal: CurrentPrincipal, db: Database, response: Response,
                 if_match: str | None = IfMatch) -> AssetOut:
    asset = assets.update_asset(db, principal, asset_id, request, if_match)
    response.headers["ETag"] = entity_tag(asset.id, asset.updated_at)
    return asset


@router.delete("/{asset_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response, response_model=None,
               summary="Soft-delete an asset; lineage and audit history are preserved")
def delete_asset(asset_id: str, principal: CurrentPrincipal, db: Database) -> Response:
    assets.delete_asset(db, principal, asset_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{asset_id}/preview", response_model=PreviewResponse, summary="Best visual preview (thumbnail first)")
def preview(asset_id: str, principal: CurrentPrincipal, db: Database) -> PreviewResponse:
    return assets.preview(db, principal, asset_id)


@router.get("/{asset_id}/download", response_model=DeliveryResponse,
            summary="Delivery plan: CDN, presigned S3 URL (default for large) or proxy (small/restricted)")
def download(asset_id: str, principal: CurrentPrincipal, db: Database) -> DeliveryResponse:
    return assets.plan_delivery(db, principal, asset_id)


@router.get("/{asset_id}/content", summary="Proxy a small or restricted object with single-range support",
            responses={206: {"description": "Partial content"}, 416: {"model": ProblemDetail}})
def content(asset_id: str, principal: CurrentPrincipal, db: Database,
            range_header: str | None = Header(default=None, alias="Range")) -> StreamingResponse:
    result = assets.open_content(db, principal, asset_id, range_header)
    return StreamingResponse(result["body"].iter_chunks(chunk_size=256 * 1024), status_code=result["status"],
                             media_type=result["media_type"], headers=result["headers"])
