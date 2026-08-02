"""OpenSearch projection with a PostgreSQL fallback for graceful degradation."""
from __future__ import annotations

import base64
import json
from datetime import datetime
from typing import Any

from opensearchpy import OpenSearch
from opensearchpy.exceptions import OpenSearchException
from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.orm import Session

from .config import get_settings
from .models import Asset, User
from .observability import observe_search
from .schemas import AssetOut, AssetSearchRequest, AssetSearchResponse


class SearchService:
    """Maintain and query an eventually consistent asset-search projection."""

    def __init__(self) -> None:
        settings = get_settings()
        self.index = settings.opensearch_index
        self.client = OpenSearch(
            hosts=[settings.opensearch_url],
            use_ssl=False,
            verify_certs=False,
            timeout=3,
            max_retries=1,
            retry_on_timeout=False,
        )

    def ensure_index(self) -> None:
        """Create the asset index with stable mappings when absent."""
        if self.client.indices.exists(index=self.index):
            return
        self.client.indices.create(
            index=self.index,
            body={
                "settings": {
                    "index": {
                        "number_of_shards": 2,
                        "number_of_replicas": 0,
                        "refresh_interval": "2s",
                    }
                },
                "mappings": {
                    "dynamic_templates": [
                        {
                            "metadata_strings": {
                                "path_match": "metadata.*",
                                "match_mapping_type": "string",
                                "mapping": {
                                    "type": "text",
                                    "fields": {"keyword": {"type": "keyword", "ignore_above": 512}},
                                },
                            }
                        }
                    ],
                    "properties": {
                        "tenant_id": {"type": "keyword"},
                        "asset_type": {"type": "keyword"},
                        "media_type": {"type": "keyword"},
                        "filename": {"type": "text", "fields": {"keyword": {"type": "keyword"}}},
                        "object_key": {"type": "text", "fields": {"keyword": {"type": "keyword"}}},
                        "status": {"type": "keyword"},
                        "size_bytes": {"type": "long"},
                        "metadata": {"type": "object", "dynamic": True},
                        "created_at": {"type": "date"},
                    },
                },
            },
        )

    @staticmethod
    def document(asset: Asset) -> dict[str, Any]:
        """Convert a relational asset into the search document contract."""
        return {
            "tenant_id": asset.tenant_id,
            "asset_type": asset.asset_type,
            "media_type": asset.media_type,
            "filename": asset.filename,
            "object_key": asset.object_key,
            "status": asset.status,
            "size_bytes": asset.size_bytes,
            "metadata": asset.metadata_json,
            "created_at": asset.created_at.isoformat(),
        }

    def index_asset(self, asset: Asset, refresh: bool = False) -> None:
        """Create or replace one asset in the search projection."""
        self.ensure_index()
        self.client.index(
            index=self.index,
            id=asset.id,
            body=self.document(asset),
            refresh="wait_for" if refresh else False,
        )

    def bulk_index(self, assets: list[Asset], refresh: bool = False) -> None:
        """Index a collection using the OpenSearch bulk endpoint."""
        if not assets:
            return
        self.ensure_index()
        lines: list[str] = []
        for asset in assets:
            lines.append(json.dumps({"index": {"_index": self.index, "_id": asset.id}}))
            lines.append(json.dumps(self.document(asset), separators=(",", ":"), default=str))
        self.client.bulk(body="\n".join(lines) + "\n", refresh=refresh)

    def refresh(self) -> None:
        """Refresh the projection after a bounded batch."""
        self.client.indices.refresh(index=self.index)

    def delete_asset(self, asset_id: str, *, suppress_errors: bool = True) -> None:
        """Remove an asset from the search projection if present."""
        try:
            self.client.delete(index=self.index, id=asset_id, ignore=[404])
        except OpenSearchException:
            if suppress_errors:
                return
            raise

    def search(self, db: Session, user: User, request: AssetSearchRequest) -> AssetSearchResponse:
        """Search OpenSearch and transparently fall back to PostgreSQL."""
        try:
            with observe_search("opensearch"):
                return self._search_opensearch(db, user, request)
        except (OpenSearchException, ConnectionError, ValueError, KeyError, TimeoutError):
            with observe_search("postgresql"):
                return self._search_postgresql(db, user, request)

    def _filters(self, user: User, request: AssetSearchRequest) -> list[dict[str, Any]]:
        filters: list[dict[str, Any]] = [{"term": {"tenant_id": user.tenant_id}}]
        filters.append({"bool": {"must_not": [{"term": {"status": "deleted"}}]}})
        if request.asset_types:
            filters.append({"terms": {"asset_type": request.asset_types}})
        if request.statuses:
            filters.append({"terms": {"status": request.statuses}})
        if request.media_types:
            filters.append({"terms": {"media_type": request.media_types}})
        for key, value in request.metadata.items():
            filters.append({"term": {f"metadata.{key}.keyword": value}})
        return filters

    def _search_opensearch(
        self, db: Session, user: User, request: AssetSearchRequest
    ) -> AssetSearchResponse:
        self.ensure_index()
        must: list[dict[str, Any]] = []
        if request.query:
            must.append(
                {
                    "multi_match": {
                        "query": request.query,
                        "fields": ["filename^5", "object_key^2", "metadata.*"],
                        "type": "best_fields",
                        "fuzziness": "AUTO",
                    }
                }
            )
        body: dict[str, Any] = {
            "size": request.page_size,
            "query": {"bool": {"filter": self._filters(user, request), "must": must}},
            "sort": [{"created_at": "desc"}, {"_id": "desc"}],
            "track_total_hits": True,
            "aggs": {
                "asset_types": {"terms": {"field": "asset_type", "size": 50}},
                "statuses": {"terms": {"field": "status", "size": 20}},
                "media_types": {"terms": {"field": "media_type", "size": 50}},
            },
        }
        if request.cursor:
            body["search_after"] = json.loads(
                base64.urlsafe_b64decode(request.cursor.encode()).decode()
            )
        response = self.client.search(index=self.index, body=body)
        hits = response["hits"]["hits"]
        ids = [hit["_id"] for hit in hits]
        rows = (
            list(
                db.scalars(
                    select(Asset).where(
                        Asset.id.in_(ids),
                        Asset.tenant_id == user.tenant_id,
                        Asset.status != "deleted",
                    )
                )
            )
            if ids
            else []
        )
        by_id = {asset.id: asset for asset in rows}
        items = [AssetOut.model_validate(by_id[asset_id]) for asset_id in ids if asset_id in by_id]
        next_cursor = None
        if hits and len(hits) == request.page_size:
            next_cursor = base64.urlsafe_b64encode(
                json.dumps(hits[-1]["sort"]).encode()
            ).decode()
        aggregations = response.get("aggregations", {})
        facets = {
            "asset_type": {
                bucket["key"]: int(bucket["doc_count"])
                for bucket in aggregations.get("asset_types", {}).get("buckets", [])
            },
            "status": {
                bucket["key"]: int(bucket["doc_count"])
                for bucket in aggregations.get("statuses", {}).get("buckets", [])
            },
            "media_type": {
                bucket["key"]: int(bucket["doc_count"])
                for bucket in aggregations.get("media_types", {}).get("buckets", [])
            },
        }
        return AssetSearchResponse(
            items=items,
            next_cursor=next_cursor,
            total=int(response["hits"]["total"]["value"]),
            search_backend="opensearch",
            facets=facets,
        )

    def _search_postgresql(
        self, db: Session, user: User, request: AssetSearchRequest
    ) -> AssetSearchResponse:
        predicates = [Asset.tenant_id == user.tenant_id, Asset.status != "deleted"]
        if request.asset_types:
            predicates.append(Asset.asset_type.in_(request.asset_types))
        if request.statuses:
            predicates.append(Asset.status.in_(request.statuses))
        if request.media_types:
            predicates.append(Asset.media_type.in_(request.media_types))
        if request.query:
            pattern = f"%{request.query}%"
            predicates.append(
                or_(
                    Asset.filename.ilike(pattern),
                    Asset.object_key.ilike(pattern),
                    cast(Asset.metadata_json, String).ilike(pattern),
                )
            )
        for key, value in request.metadata.items():
            predicates.append(cast(Asset.metadata_json, String).ilike(f'%"{key}":%{value}%'))

        query = select(Asset).where(*predicates)
        if request.cursor:
            created_at, asset_id = self._decode_sql_cursor(request.cursor)
            query = query.where(
                or_(
                    Asset.created_at < created_at,
                    (Asset.created_at == created_at) & (Asset.id < asset_id),
                )
            )
        rows = list(
            db.scalars(
                query.order_by(Asset.created_at.desc(), Asset.id.desc()).limit(
                    request.page_size + 1
                )
            )
        )
        has_more = len(rows) > request.page_size
        rows = rows[: request.page_size]
        next_cursor = self._encode_sql_cursor(rows[-1]) if has_more and rows else None

        total = int(
            db.scalar(select(func.count()).select_from(Asset).where(*predicates)) or 0
        )
        type_rows = db.execute(
            select(Asset.asset_type, func.count()).where(*predicates).group_by(Asset.asset_type)
        ).all()
        status_rows = db.execute(
            select(Asset.status, func.count()).where(*predicates).group_by(Asset.status)
        ).all()
        media_rows = db.execute(
            select(Asset.media_type, func.count()).where(*predicates).group_by(Asset.media_type)
        ).all()
        return AssetSearchResponse(
            items=[AssetOut.model_validate(asset) for asset in rows],
            next_cursor=next_cursor,
            total=total,
            search_backend="postgresql",
            facets={
                "asset_type": {key: int(value) for key, value in type_rows},
                "status": {key: int(value) for key, value in status_rows},
                "media_type": {key: int(value) for key, value in media_rows},
            },
        )

    @staticmethod
    def _encode_sql_cursor(asset: Asset) -> str:
        raw = f"{asset.created_at.isoformat()}|{asset.id}".encode()
        return base64.urlsafe_b64encode(raw).decode()

    @staticmethod
    def _decode_sql_cursor(cursor: str) -> tuple[datetime, str]:
        raw = base64.urlsafe_b64decode(cursor.encode()).decode()
        timestamp, asset_id = raw.rsplit("|", 1)
        return datetime.fromisoformat(timestamp), asset_id

    def ping(self) -> bool:
        """Return whether OpenSearch is reachable."""
        try:
            return bool(self.client.ping())
        except OpenSearchException:
            return False


search_service = SearchService()
