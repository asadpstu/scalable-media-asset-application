"""Asset registration, metadata updates, statistics and delivery decisions.

Delivery decision (``plan_delivery``):

==========================  =========================================================
CDN                         configured, visibility ``public``, CDN asset type ≤ cap
presigned URL (default)     large objects; S3 serves bytes and Range requests
                            directly, API threads never stream video. ``restricted``
                            assets get a short-lived URL and an audit record
proxy                       small objects (≤ PROXY_DELIVERY_MAX_BYTES), authorized
                            on every request; ``restricted`` reads are audited
==========================  =========================================================

Only ``public`` assets may be cached by shared caches. Everything the API itself
serves is authenticated, so its responses are ``private``.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from botocore.exceptions import ClientError
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.errors import Conflict, Forbidden, NotFound, PayloadTooLarge, RangeNotSatisfiable
from app.core.http import entity_tag, require_match
from app.core.metrics import DELIVERY_DECISIONS
from app.infra.cache import asset_key, get_cache, statistics_key
from app.infra.storage import get_storage, is_not_found, version_args
from app.models import Asset, AssetStatus, AssetVisibility, utc_now
from app.schemas import AssetCreate, AssetOut, AssetStatistics, AssetUpdate, DeliveryResponse, PreviewResponse

from . import lineage, pipelines, tenancy
from .auth import Principal
from .events import audit, invalidate_assets, outbox
from .idempotency import IdempotencyGuard, Replay
from .integrity import hash_inline, mismatch

_FILENAME_SAFE = re.compile(r"[^A-Za-z0-9._ ()-]")
_RANGE = re.compile(r"^bytes=(\d*)-(\d*)$")


def safe_filename(value: str) -> str:
    """Normalize an untrusted display filename for object keys and headers."""
    leaf = value.replace("\\", "/").rsplit("/", 1)[-1].strip()
    cleaned = _FILENAME_SAFE.sub("_", leaf)[:255].lstrip(".")
    return cleaned or "asset.bin"


def assert_tenant_prefix(tenant_id: str, object_key: str) -> None:
    """Shared storage credentials must never register another tenant's object."""
    if not object_key.startswith(f"{tenant_id}/") or ".." in object_key.split("/"):
        raise Forbidden("Object keys must use the authenticated tenant prefix", code="foreign_object_key")


def get_asset(db: Session, principal: Principal, asset_id: str) -> Asset:
    return lineage.get_visible_asset(db, principal.tenant_id, asset_id)


def get_asset_cached(db: Session, principal: Principal, asset_id: str) -> AssetOut:
    """Hot path: local LRU → Redis → PostgreSQL (single-flight on miss)."""

    def load() -> dict[str, Any] | None:
        return AssetOut.model_validate(get_asset(db, principal, asset_id)).model_dump(mode="json")

    payload = get_cache().get_or_load(asset_key(principal.tenant_id, asset_id), load, local=True)
    if payload is None:
        raise NotFound("Asset not found", code="asset_not_found")
    return AssetOut.model_validate(payload)


def register_asset(
    db: Session, principal: Principal, request: AssetCreate, idempotency_key: str | None
) -> tuple[int, dict[str, Any]]:
    """Durably register an existing S3 object; success only after commit."""
    guard = IdempotencyGuard(db, principal.tenant_id, "POST:/assets", idempotency_key, request.model_dump(mode="json"))
    replay: Replay | None = guard.begin()
    if replay:
        return replay.status_code, replay.body
    settings = get_settings()
    bucket = request.bucket or settings.s3_bucket
    if bucket != settings.s3_bucket:
        raise Forbidden("Only the platform asset bucket can be registered", code="foreign_bucket")
    assert_tenant_prefix(principal.tenant_id, request.object_key)
    try:  # an asset is never AVAILABLE without a stored object behind it
        provider = get_storage("api").head(request.object_key, bucket)
    except ClientError as exc:
        if is_not_found(exc):
            raise Conflict("Object does not exist in storage", code="object_missing") from exc
        raise
    if request.size_bytes and provider["size_bytes"] != request.size_bytes:
        raise Conflict("Declared size does not match the stored object", code="size_mismatch")
    size_bytes = int(provider.get("size_bytes") or request.size_bytes)
    version = request.object_version or str(provider.get("version_id") or "v1")
    # The request's checksum is a claim; hash the bytes (or defer to a worker for large objects).
    digest = hash_inline(get_storage("api"), request.object_key, bucket, version, size_bytes)
    if mismatch(request.checksum_sha256, digest):
        raise Conflict("Stored bytes do not match the declared SHA-256", code="checksum_mismatch")
    tenancy.assert_not_suspended(db, principal.tenant_id)
    tenancy.reserve_storage(db, principal.tenant_id, size_bytes)
    asset = Asset(
        tenant_id=principal.tenant_id,
        asset_type=request.asset_type,
        media_type=request.media_type,
        filename=safe_filename(request.filename),
        bucket=bucket,
        object_key=request.object_key,
        object_version=version,
        size_bytes=size_bytes,
        checksum_sha256=digest or request.checksum_sha256,
        checksum_verified_at=utc_now() if digest else None,
        integrity_status=("verified" if request.checksum_sha256 else "baselined") if digest else None,
        etag=provider.get("etag"),
        status=AssetStatus.AVAILABLE.value if digest else AssetStatus.VERIFYING.value,
        visibility=_checked_visibility(principal, request.visibility),
        metadata_json=request.metadata,
    )
    db.add(asset)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise Conflict("Asset object is already registered", code="asset_exists") from exc
    audit(db, tenant_id=principal.tenant_id, actor_user_id=principal.user_id, action="asset.register",
          resource_type="asset", resource_id=asset.id)
    outbox(db, principal.tenant_id, "asset", asset.id, "asset.registered", {"asset_id": asset.id})
    verification = None
    if digest is None:  # too large to hash in the request: a worker verifies before it is downloadable
        verification = pipelines.create_execution(
            db, principal, asset.id, f"Verify {asset.filename}", "integrity_check", {}, enforce_quota=False)
    body = AssetOut.model_validate(asset).model_dump(mode="json")
    guard.complete(201, body)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise Conflict("Asset object is already registered", code="asset_exists") from exc
    invalidate_assets(principal.tenant_id, [asset.id])
    if verification is not None:
        pipelines.dispatch_now(verification.id)
    return 201, body


def _checked_visibility(principal: Principal, visibility: str) -> str:
    """Publishing bytes without authentication is an admin decision."""
    if visibility == AssetVisibility.PUBLIC.value and principal.role not in {"admin", "platform_admin"}:
        raise Forbidden("Only an administrator can make an asset public", code="visibility_forbidden")
    return visibility


def update_asset(db: Session, principal: Principal, asset_id: str, request: AssetUpdate,
                 if_match: str | None = None) -> AssetOut:
    get_asset(db, principal, asset_id)  # tenant check; 404 for other tenants
    asset = db.get(Asset, asset_id, with_for_update=True, populate_existing=True)
    assert asset is not None
    # compared under the row lock: two editors holding the same revision cannot both win
    require_match(if_match, entity_tag(asset.id, asset.updated_at))
    if request.status == "deleted":
        return delete_asset(db, principal, asset_id)
    if request.metadata is not None:
        asset.metadata_json = request.metadata
    if request.visibility is not None and request.visibility != asset.visibility:
        previous, asset.visibility = asset.visibility, _checked_visibility(principal, request.visibility)
        audit(db, tenant_id=principal.tenant_id, actor_user_id=principal.user_id, action="asset.visibility",
              resource_type="asset", resource_id=asset.id, details={"from": previous, "to": asset.visibility})
    audit(db, tenant_id=principal.tenant_id, actor_user_id=principal.user_id, action="asset.update",
          resource_type="asset", resource_id=asset.id, details={"fields": sorted(request.model_dump(exclude_none=True))})
    outbox(db, principal.tenant_id, "asset", asset.id, "asset.updated", {"asset_id": asset.id})
    db.commit()
    db.refresh(asset)
    invalidate_assets(principal.tenant_id, [asset.id])
    return AssetOut.model_validate(asset)


def delete_asset(db: Session, principal: Principal, asset_id: str) -> AssetOut:
    """Soft delete: lineage and audit history stay intact; bytes are released."""
    asset = get_asset(db, principal, asset_id)
    # Guarded transition: of two concurrent deletes only one matches the row, so the
    # storage budget is released exactly once.
    claimed = db.execute(
        update(Asset)
        .where(Asset.id == asset.id, Asset.tenant_id == principal.tenant_id, Asset.status != AssetStatus.DELETED.value)
        .values(status=AssetStatus.DELETED.value, deleted_at=utc_now())
        .execution_options(synchronize_session=False)
    ).rowcount
    if claimed != 1:
        db.rollback()
        raise NotFound("Asset not found", code="asset_not_found")
    db.refresh(asset)
    tenancy.release_storage(db, principal.tenant_id, int(asset.size_bytes or 0))
    audit(db, tenant_id=principal.tenant_id, actor_user_id=principal.user_id, action="asset.delete",
          resource_type="asset", resource_id=asset.id)
    outbox(db, principal.tenant_id, "asset", asset.id, "asset.deleted", {"asset_id": asset.id})
    db.commit()
    invalidate_assets(principal.tenant_id, [asset.id], lineage_changed=True)
    return AssetOut.model_validate(asset)


def statistics(db: Session, principal: Principal) -> AssetStatistics:
    cache = get_cache()
    key = statistics_key(principal.tenant_id, cache.generation(f"stats:{principal.tenant_id}"))

    def load() -> dict[str, Any]:
        filters = [Asset.tenant_id == principal.tenant_id, Asset.status != AssetStatus.DELETED.value]
        rows = db.execute(
            select(Asset.status, Asset.asset_type, func.count(), func.coalesce(func.sum(Asset.size_bytes), 0))
            .where(*filters)
            .group_by(Asset.status, Asset.asset_type)
        ).all()
        by_status: dict[str, int] = {}
        by_type: dict[str, int] = {}
        total_bytes = 0
        for status, asset_type, count, size in rows:
            by_status[status] = by_status.get(status, 0) + int(count)
            by_type[asset_type] = by_type.get(asset_type, 0) + int(count)
            total_bytes += int(size)
        return {"total": sum(by_type.values()), "total_bytes": total_bytes, "by_status": by_status, "by_type": by_type}

    return AssetStatistics.model_validate(cache.get_or_load(key, load, get_settings().statistics_cache_ttl_seconds))


# --- delivery ----------------------------------------------------------------------
def _cdn_eligible(asset: Asset) -> bool:
    settings = get_settings()
    return (
        bool(settings.cdn_base_url)
        and asset.visibility == AssetVisibility.PUBLIC.value  # a CDN URL carries no authorization
        and asset.asset_type in settings.cdn_asset_type_set
        and asset.size_bytes <= settings.cdn_max_asset_bytes
    )


def _cdn_url(asset: Asset) -> str:
    """CDN path for a PUBLIC asset. Keys are immutable (never rewritten), so the edge copy is
    the catalogued version; on a versioned bucket the version is pinned explicitly too."""
    url = f"{(get_settings().cdn_base_url or '').rstrip('/')}/{quote(asset.object_key, safe='/')}"
    pinned = version_args(asset.object_version).get("VersionId")
    return f"{url}?versionId={quote(pinned, safe='')}" if pinned else url


def plan_delivery(db: Session, principal: Principal, asset_id: str) -> DeliveryResponse:
    settings = get_settings()
    asset = get_asset(db, principal, asset_id)
    if asset.status != AssetStatus.AVAILABLE.value:
        raise Conflict("Asset is not currently available", code="asset_not_available")
    restricted = asset.visibility == AssetVisibility.RESTRICTED.value
    common: dict[str, Any] = {"size_bytes": asset.size_bytes, "media_type": asset.media_type, "etag": asset.etag}
    if _cdn_eligible(asset):
        response = DeliveryResponse(delivery_mode="cdn", url=_cdn_url(asset),
                                    selected_for="public asset served from the CDN edge", **common)
    elif asset.size_bytes <= settings.proxy_delivery_max_bytes:
        response = DeliveryResponse(
            delivery_mode="proxy",
            url=f"{settings.api_prefix}/assets/{asset.id}/content",
            selected_for="restricted asset (every read audited)" if restricted else "small object proxied with range support",
            **common,
        )
    else:
        # Large objects never stream through the API, restricted or not: a short-lived
        # URL scoped to one object keeps API capacity for metadata traffic.
        ttl = settings.restricted_download_ttl_seconds if restricted else settings.presigned_download_ttl_seconds
        response = DeliveryResponse(
            delivery_mode="presigned_url",
            url=get_storage("api").download_url(asset.object_key, asset.filename, asset.bucket, expires_in=ttl,
                                                version=asset.object_version),
            expires_in_seconds=ttl,
            selected_for=("restricted asset: short-lived link, issuance audited" if restricted
                          else "large object delivered directly by object storage (supports Range)"),
            **common,
        )
        if restricted:
            audit(db, tenant_id=principal.tenant_id, actor_user_id=principal.user_id, action="asset.download_url",
                  resource_type="asset", resource_id=asset.id, details={"expires_in_seconds": ttl})
            db.commit()
    DELIVERY_DECISIONS.labels(response.delivery_mode).inc()
    return response


def preview(db: Session, principal: Principal, asset_id: str) -> PreviewResponse:
    settings = get_settings()
    asset = get_asset(db, principal, asset_id)
    chosen = lineage.preferred_preview(db, principal.tenant_id, asset)
    use_cdn = _cdn_eligible(chosen)
    return PreviewResponse(
        asset_id=asset_id,
        preview_asset_id=chosen.id,
        media_type=chosen.media_type,
        url=_cdn_url(chosen) if use_cdn else get_storage("api").preview_url(chosen.object_key, chosen.bucket, chosen.object_version),
        expires_in_seconds=None if use_cdn else settings.presigned_download_ttl_seconds,
    )


def parse_range(header: str | None, size: int) -> tuple[int, int] | None:
    """Validate a single RFC 9110 byte range; multi-range is not supported."""
    if not header:
        return None
    match = _RANGE.match(header.strip())
    if not match or (not match.group(1) and not match.group(2)):
        raise RangeNotSatisfiable("Only a single bytes=start-end range is supported", headers={"Content-Range": f"bytes */{size}"})
    start_s, end_s = match.groups()
    if start_s == "":
        length = int(end_s)
        start, end = max(0, size - length), size - 1
    else:
        start = int(start_s)
        end = min(int(end_s), size - 1) if end_s else size - 1
    if start >= size or start > end:
        raise RangeNotSatisfiable("Requested range is outside the object", headers={"Content-Range": f"bytes */{size}"})
    return start, end


def open_content(db: Session, principal: Principal, asset_id: str, range_header: str | None) -> dict[str, Any]:
    """Proxy read for small/restricted assets with validated Range support."""
    settings = get_settings()
    asset = get_asset(db, principal, asset_id)
    if asset.status != AssetStatus.AVAILABLE.value:
        raise Conflict("Asset is not available", code="asset_not_available")
    restricted = asset.visibility == AssetVisibility.RESTRICTED.value
    if asset.size_bytes > settings.proxy_delivery_max_bytes:
        raise PayloadTooLarge("Large assets are delivered directly by object storage; use /download", code="use_direct_delivery")
    byte_range = parse_range(range_header, asset.size_bytes)
    s3_range = f"bytes={byte_range[0]}-{byte_range[1]}" if byte_range else None
    response = get_storage("api").get_object(asset.object_key, s3_range, asset.bucket, version=asset.object_version)
    headers = {
        "Accept-Ranges": "bytes",
        "ETag": str(response.get("ETag", "")),
        "Content-Length": str(response.get("ContentLength", asset.size_bytes)),
        "Content-Disposition": f'inline; filename="{safe_filename(asset.filename)}"',
        # Authenticated bytes: the browser may keep them, a shared cache never may.
        "Cache-Control": settings.private_cache_control if restricted else settings.private_immutable_cache_control,
    }
    if response.get("ContentRange"):
        headers["Content-Range"] = response["ContentRange"]
    if restricted:  # restricted reads are individually audited
        audit(db, tenant_id=principal.tenant_id, actor_user_id=principal.user_id, action="asset.content.read",
              resource_type="asset", resource_id=asset.id, details={"range": s3_range})
        db.commit()
    return {"body": response["Body"], "status": 206 if byte_range else 200, "media_type": asset.media_type, "headers": headers}
