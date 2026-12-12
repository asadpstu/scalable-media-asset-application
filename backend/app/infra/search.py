"""OpenSearch projection with a PostgreSQL fallback.

PostgreSQL is the source of truth. OpenSearch is an eventually consistent
projection fed by the outbox dispatcher; if it is down or disabled, search
degrades to keyset-paginated SQL (``search_backend`` tells the client which).
"""
from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from opensearchpy import OpenSearch
from opensearchpy.exceptions import OpenSearchException
from sqlalchemy import func, or_, select, type_coerce
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import ValidationFailed
from app.core.metrics import SEARCH_LATENCY, SEARCH_OPERATIONS
from app.infra.cache import get_cache, search_key
from app.models import Asset
from app.schemas import AssetOut, AssetSearchRequest, AssetSearchResponse


class BulkIndexItemErrors(OpenSearchException):
    """Some documents of a bulk request were refused; the rest were indexed."""

    def __init__(self, asset_ids: list[str], error_types: list[str]) -> None:
        self.asset_ids = asset_ids
        self.error_types = error_types
        super().__init__(f"bulk indexing refused {len(asset_ids)} document(s): {', '.join(error_types)}")


INDEX_BODY: dict[str, Any] = {
    "settings": {
        "index": {
            "number_of_shards": 2,
            "number_of_replicas": 0,
            "refresh_interval": "2s",
            # Metadata is free-form and every tenant shares this index: the first value seen fixes
            # a field's type (robot = 7 makes metadata.robot a number). A later value of another type
            # (robot = "arm-01", possibly another tenant's) is then left out of the index for that
            # field only, instead of the whole document being refused. PostgreSQL keeps the value.
            "mapping": {"ignore_malformed": True},
        },
        "analysis": {
            # "robot_run-07.mp4" -> robot, run, 07, mp4 (standard keeps "run-07.mp4" whole)
            "filter": {"name_parts": {"type": "word_delimiter_graph", "preserve_original": True}},
            "analyzer": {"name": {"type": "custom", "tokenizer": "whitespace", "filter": ["name_parts", "lowercase"]}},
        },
    },
    "mappings": {
        "dynamic_templates": [
            {
                "metadata_strings": {
                    "path_match": "metadata.*",
                    "match_mapping_type": "string",
                    "mapping": {"type": "text", "fields": {"keyword": {"type": "keyword", "ignore_above": 512}}},
                }
            }
        ],
        "properties": {
            "tenant_id": {"type": "keyword"},
            "asset_type": {"type": "keyword"},
            "media_type": {"type": "keyword"},
            "filename": {"type": "text", "analyzer": "name", "fields": {"keyword": {"type": "keyword", "ignore_above": 1024}}},
            "object_key": {"type": "text", "analyzer": "name", "fields": {"keyword": {"type": "keyword", "ignore_above": 1024}}},
            "status": {"type": "keyword"},
            "size_bytes": {"type": "long"},
            "metadata": {"type": "object", "dynamic": True},
            "created_at": {"type": "date"},
        },
    },
}


def encode_cursor(value: Any) -> str:
    return base64.urlsafe_b64encode(json.dumps(value, default=str).encode()).decode()


def decode_cursor(cursor: str) -> Any:
    try:
        return json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValidationFailed("Invalid pagination cursor", code="invalid_cursor") from exc


# sort name -> (PostgreSQL column attribute name, OpenSearch field, descending?)
SORTS: dict[str, tuple[str, str, bool]] = {
    "newest": ("created_at", "created_at", True),
    "oldest": ("created_at", "created_at", False),
    "largest": ("size_bytes", "size_bytes", True),
    "smallest": ("size_bytes", "size_bytes", False),
    "name_asc": ("filename", "filename.keyword", False),
    "name_desc": ("filename", "filename.keyword", True),
}


def sort_cursor(sort: str, after: list[Any]) -> str:
    return encode_cursor({"sort": sort, "after": after})


def cursor_after(cursor: str, sort: str) -> list[Any]:
    """The keyset position stored in a cursor; a cursor from another sort order is refused."""
    value = decode_cursor(cursor)
    if isinstance(value, list) and sort == "newest":
        return value  # cursors issued before sorting existed
    if not isinstance(value, dict) or value.get("sort") != sort or not isinstance(value.get("after"), list) \
            or len(value["after"]) != 2:
        raise ValidationFailed("This cursor belongs to a different sort order", code="invalid_cursor")
    return value["after"]


class SearchService:
    def __init__(self) -> None:
        settings = get_settings()
        self.enabled = settings.search_enabled
        self.index = settings.opensearch_index
        self.client = OpenSearch(
            hosts=[settings.opensearch_url],
            use_ssl=False,
            verify_certs=False,
            timeout=1.5,
            max_retries=0,
            pool_maxsize=32,  # sync endpoints run on a threadpool: share connections, don't churn them
            retry_on_timeout=False,
        )
        self._index_ready = False
        self._unavailable_until = 0.0  # skip OpenSearch briefly after a failure

    # --- projection maintenance ----------------------------------------
    def ensure_index(self) -> None:
        if self._index_ready:
            return
        if not self.client.indices.exists(index=self.index):
            self.client.indices.create(index=self.index, body=INDEX_BODY)
        self._index_ready = True

    @staticmethod
    def document(asset: Asset) -> dict[str, Any]:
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
        self.ensure_index()
        self.client.index(index=self.index, id=asset.id, body=self.document(asset), refresh="wait_for" if refresh else False)

    def bulk_index(self, assets: list[Asset], refresh: bool = False) -> None:
        if not assets:
            return
        self.ensure_index()
        lines: list[str] = []
        for asset in assets:
            lines.append(json.dumps({"index": {"_index": self.index, "_id": asset.id}}))
            lines.append(json.dumps(self.document(asset), separators=(",", ":"), default=str))
        response = self.client.bulk(body="\n".join(lines) + "\n", refresh=refresh)
        if response.get("errors"):
            failed = [item for item in (entry.get("index", {}) for entry in response.get("items", [])) if item.get("error")]
            raise BulkIndexItemErrors(
                [str(item.get("_id")) for item in failed],
                sorted({str(item["error"].get("type", "unknown")) for item in failed}),
            )

    def delete_asset(self, asset_id: str) -> None:
        self.client.delete(index=self.index, id=asset_id, ignore=[404])

    # --- querying --------------------------------------------------------
    def search(self, db: Session, tenant_id: str, request: AssetSearchRequest) -> AssetSearchResponse:
        """Cached per catalog generation: dashboards and clients repeat the same queries."""
        ttl = get_settings().search_cache_ttl_seconds
        cache = get_cache()
        generation = cache.generation(f"search:{tenant_id}") if ttl else -1
        if generation < 0:  # caching off, or Redis unavailable: never serve a result we cannot invalidate
            return self._search_uncached(db, tenant_id, request)
        digest = hashlib.sha256(request.model_dump_json().encode()).hexdigest()[:32]
        payload = cache.get_or_load(
            search_key(tenant_id, generation, digest),
            lambda: self._search_uncached(db, tenant_id, request).model_dump(mode="json"),
            ttl, local=True,
        )
        return AssetSearchResponse.model_validate(payload)

    def _search_uncached(self, db: Session, tenant_id: str, request: AssetSearchRequest) -> AssetSearchResponse:
        if self.enabled and time.monotonic() >= self._unavailable_until:
            started = time.perf_counter()
            try:
                result = self._search_opensearch(db, tenant_id, request)
                SEARCH_OPERATIONS.labels("opensearch", "success").inc()
                return result
            except (OpenSearchException, ConnectionError, TimeoutError, KeyError):
                SEARCH_OPERATIONS.labels("opensearch", "error").inc()
                self._unavailable_until = time.monotonic() + 10
            finally:
                SEARCH_LATENCY.labels("opensearch").observe(time.perf_counter() - started)
        started = time.perf_counter()
        try:
            result = self._search_postgresql(db, tenant_id, request)
            SEARCH_OPERATIONS.labels("postgresql", "success").inc()
            return result
        finally:
            SEARCH_LATENCY.labels("postgresql").observe(time.perf_counter() - started)

    @staticmethod
    def _filters(tenant_id: str, request: AssetSearchRequest) -> list[dict[str, Any]]:
        filters: list[dict[str, Any]] = [
            {"term": {"tenant_id": tenant_id}},  # tenant isolation is a mandatory filter
            {"bool": {"must_not": [{"term": {"status": "deleted"}}]}},
        ]
        if request.asset_types:
            filters.append({"terms": {"asset_type": request.asset_types}})
        if request.statuses:
            filters.append({"terms": {"status": request.statuses}})
        if request.media_types:
            filters.append({"terms": {"media_type": request.media_types}})
        if request.created_after or request.created_before:
            bounds: dict[str, str] = {}
            if request.created_after:
                bounds["gte"] = request.created_after.isoformat()
            if request.created_before:
                bounds["lt"] = request.created_before.isoformat()
            filters.append({"range": {"created_at": bounds}})
        for key, value in request.metadata.items():
            filters.append({"term": {f"metadata.{key}.keyword" if isinstance(value, str) else f"metadata.{key}": value}})
        return filters

    @staticmethod
    def _text_query(text: str) -> dict[str, Any]:
        """Whole words tolerate typos; the last word also matches as a prefix (search as you type)."""
        return {
            "bool": {
                "should": [
                    {
                        # typo tolerance on names only: fuzzy expansion over every dynamic
                        # metadata field was the most expensive part of each search
                        "multi_match": {
                            "query": text,
                            "fields": ["filename^5", "object_key^2"],
                            "type": "best_fields",
                            "fuzziness": "AUTO",
                        }
                    },
                    {"multi_match": {"query": text, "fields": ["metadata.*"], "lenient": True}},
                    {"multi_match": {"query": text, "fields": ["filename^5", "object_key^2"], "type": "bool_prefix"}},
                ],
                "minimum_should_match": 1,
            }
        }

    def _search_opensearch(self, db: Session, tenant_id: str, request: AssetSearchRequest) -> AssetSearchResponse:
        self.ensure_index()
        order = "desc" if SORTS[request.sort][2] else "asc"
        must: list[dict[str, Any]] = []
        if request.query:
            must.append(self._text_query(request.query))
        body: dict[str, Any] = {
            "size": request.page_size,
            "query": {"bool": {"filter": self._filters(tenant_id, request), "must": must}},
            "sort": [{SORTS[request.sort][1]: order}, {"_id": order}],
            "track_total_hits": True if request.include_total else 10_000,
        }
        if not request.cursor:  # facets describe the whole result set: compute them for the first page only
            body["aggs"] = {
                "asset_type": {"terms": {"field": "asset_type", "size": 50}},
                "status": {"terms": {"field": "status", "size": 20}},
                "media_type": {"terms": {"field": "media_type", "size": 50}},
            }
        if request.cursor:
            body["search_after"] = cursor_after(request.cursor, request.sort)
        response = self.client.search(index=self.index, body=body)
        hits = response["hits"]["hits"]
        ids = [hit["_id"] for hit in hits]
        rows: Iterable[Asset] = (
            db.scalars(select(Asset).where(Asset.id.in_(ids), Asset.tenant_id == tenant_id, Asset.status != "deleted"))
            if ids
            else []
        )
        by_id = {asset.id: asset for asset in rows}
        items = [AssetOut.model_validate(by_id[asset_id]) for asset_id in ids if asset_id in by_id]
        next_cursor = sort_cursor(request.sort, hits[-1]["sort"]) if hits and len(hits) == request.page_size else None
        aggregations = response.get("aggregations", {})
        facets = {
            name: {b["key"]: int(b["doc_count"]) for b in aggregations.get(name, {}).get("buckets", [])}
            for name in ("asset_type", "status", "media_type")
        }
        return AssetSearchResponse(
            items=items,
            next_cursor=next_cursor,
            total=int(response["hits"]["total"]["value"]),
            search_backend="opensearch",
            facets=facets,
        )

    def _search_postgresql(self, db: Session, tenant_id: str, request: AssetSearchRequest) -> AssetSearchResponse:
        predicates = [Asset.tenant_id == tenant_id, Asset.status != "deleted"]
        if request.asset_types:
            predicates.append(Asset.asset_type.in_(request.asset_types))
        if request.statuses:
            predicates.append(Asset.status.in_(request.statuses))
        if request.media_types:
            predicates.append(Asset.media_type.in_(request.media_types))
        if request.created_after:
            predicates.append(Asset.created_at >= request.created_after)
        if request.created_before:
            predicates.append(Asset.created_at < request.created_before)
        if request.query:
            escaped = request.query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            pattern = f"%{escaped}%"
            predicates.append(or_(Asset.filename.ilike(pattern, escape="\\"), Asset.object_key.ilike(pattern, escape="\\")))
        if request.metadata:
            predicates.append(type_coerce(Asset.metadata_json, JSONB).contains(request.metadata))  # JSONB @> uses the GIN index

        query = select(Asset).where(*predicates)
        attribute, _, descending = SORTS[request.sort]
        column = getattr(Asset, attribute)
        if request.cursor:
            raw_value, asset_id = cursor_after(request.cursor, request.sort)
            try:
                value: Any = datetime.fromisoformat(raw_value) if attribute == "created_at" else (
                    int(raw_value) if attribute == "size_bytes" else str(raw_value))
            except (TypeError, ValueError) as exc:
                raise ValidationFailed("Invalid pagination cursor", code="invalid_cursor") from exc
            if descending:
                query = query.where(or_(column < value, (column == value) & (Asset.id < asset_id)))
            else:
                query = query.where(or_(column > value, (column == value) & (Asset.id > asset_id)))
        ordering = (column.desc(), Asset.id.desc()) if descending else (column.asc(), Asset.id.asc())
        rows = list(db.scalars(query.order_by(*ordering).limit(request.page_size + 1)))
        has_more = len(rows) > request.page_size
        rows = rows[: request.page_size]
        last = rows[-1] if rows else None
        last_value = getattr(last, attribute) if last is not None else None
        next_cursor = sort_cursor(request.sort, [
            last_value.isoformat() if isinstance(last_value, datetime) else last_value, last.id,
        ]) if has_more and last is not None else None

        total = None
        facets: dict[str, dict[str, int]] = {}
        if request.include_total:
            total = int(db.scalar(select(func.count()).select_from(Asset).where(*predicates)) or 0)
            for name, column in (("asset_type", Asset.asset_type), ("status", Asset.status), ("media_type", Asset.media_type)):
                facets[name] = {k: int(v) for k, v in db.execute(select(column, func.count()).where(*predicates).group_by(column))}
        return AssetSearchResponse(
            items=[AssetOut.model_validate(asset) for asset in rows],
            next_cursor=next_cursor,
            total=total,
            search_backend="postgresql",
            facets=facets,
        )

    def ping(self) -> bool:
        if not self.enabled:
            return True
        try:
            return bool(self.client.ping())
        except OpenSearchException:
            return False


_search: SearchService | None = None
_lock = threading.Lock()


def get_search() -> SearchService:
    global _search
    with _lock:
        if _search is None:
            _search = SearchService()
        return _search
