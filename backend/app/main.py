"""FastAPI application for the scalable media asset platform."""
from __future__ import annotations

import asyncio
import json
import math
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any
from urllib.parse import quote

from botocore.exceptions import BotoCoreError, ClientError
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response, StreamingResponse
from prometheus_client import make_asgi_app
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .cache import cache
from .config import get_settings
from .db import SessionLocal, get_db
from .lineage import lineage_service
from .models import (
    Asset,
    AssetStatus,
    AuditEvent,
    IdempotencyRecord,
    JobEvent,
    JobStatus,
    OutboxEvent,
    PipelineExecution,
    ProcessingJob,
    Tenant,
    TenantQuota,
    Transformation,
    TransformationInput,
    TransformationOutput,
    UploadPartRecord,
    UploadSession,
    User,
    utc_now,
)
from .observability import (
    DELIVERY_DECISIONS,
    DEPENDENCY_HEALTH,
    OUTBOX_OLDEST_AGE_SECONDS,
    OUTBOX_PENDING_EVENTS,
    PIPELINE_QUEUED,
    RATE_LIMIT_REJECTIONS,
    UPLOAD_BYTES,
    instrument_request,
)
from .quotas import (
    QuotaExceeded,
    assert_pipeline_allowed,
    assert_upload_allowed,
    current_usage,
    ensure_quota,
)
from .schemas import (
    AssetCreate,
    AssetOut,
    AssetSearchRequest,
    AssetSearchResponse,
    AssetStatistics,
    AssetUpdate,
    DeliveryResponse,
    LineageGraph,
    LineageNode,
    CurrentUserOut,
    LoginRequest,
    PipelineCreate,
    PipelineDetail,
    PipelineExecutionOut,
    PipelineSummary,
    PreviewResponse,
    ProblemDetail,
    ProcessingJobOut,
    SetupRequest,
    SetupStatus,
    TenantAdminOut,
    TenantCreateRequest,
    TenantQuotaUpdate,
    TenantUsage,
    TokenResponse,
    TransformationCreate,
    UploadComplete,
    UploadCompleteResponse,
    UploadCreate,
    UploadCreateResponse,
    UploadPart,
    UploadPartComplete,
    UploadPartRequest,
    UploadSessionOut,
)
from .search import search_service
from .security import create_access_token, current_user, hash_password, verify_password
from .storage import storage
from .dispatcher import dispatch_execution

settings = get_settings()

OPENAPI_TAGS = [
    {"name": "Authentication", "description": "Issue signed tenant-scoped bearer tokens."},
    {"name": "Assets", "description": "Register, search, preview, update, and deliver media assets."},
    {"name": "Uploads", "description": "Create, pause, resume, complete, and abort direct multipart uploads."},
    {"name": "Lineage", "description": "Register and traverse reproducible transformation graphs."},
    {"name": "Pipelines", "description": "Execute real FFmpeg/Pillow processing and observe progress via SSE."},
    {"name": "Tenancy", "description": "Inspect tenant quotas and noisy-neighbour protection."},
    {"name": "Administration", "description": "Create isolated workspaces and assign durable capacity budgets."},
    {"name": "Operations", "description": "Health, readiness, metrics, and dependency visibility."},
]

app = FastAPI(
    title=settings.app_name,
    version="3.2.0",
    summary="Multi-tenant media catalog, real processing, direct delivery, and lineage API",
    description=(
        "A production-oriented implementation of a scalable media asset server. "
        "Video uploads automatically trigger real FFprobe/FFmpeg/Pillow processing, "
        "register every derived object, persist transformation lineage, index searchable "
        "metadata, and stream durable progress events.\n\n"
        "On a fresh installation, create the first workspace through **POST /api/v1/auth/setup**. "
        "Then authenticate through **POST /api/v1/auth/login**. All resource APIs are tenant scoped."
    ),
    openapi_tags=OPENAPI_TAGS,
    contact={"name": "Media Platform Engineering"},
    license_info={"name": "Technical assignment reference implementation"},
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=[
        "Authorization",
        "Content-Type",
        "Idempotency-Key",
        "X-Request-ID",
        "Range",
    ],
    expose_headers=["X-Request-ID", "ETag", "Content-Range", "Accept-Ranges"],
)
app.middleware("http")(instrument_request)
app.mount("/metrics", make_asgi_app())


@app.exception_handler(HTTPException)
async def http_problem(request: Request, exc: HTTPException) -> JSONResponse:
    """Return consistent RFC 7807-style errors for HTTP failures."""
    title = {
        400: "Bad request",
        401: "Unauthorized",
        403: "Forbidden",
        404: "Not found",
        409: "Conflict",
        413: "Payload too large",
        422: "Validation error",
        429: "Too many requests",
        503: "Service unavailable",
    }.get(exc.status_code, "Request failed")
    problem = ProblemDetail(
        type=f"https://media.local/problems/{title.lower().replace(' ', '-')}",
        title=title,
        status=exc.status_code,
        detail=str(exc.detail),
        instance=str(request.url.path),
        request_id=getattr(request.state, "request_id", None),
    )
    return JSONResponse(
        problem.model_dump(mode="json"),
        status_code=exc.status_code,
        headers=exc.headers or {},
    )


@app.exception_handler(RequestValidationError)
async def validation_problem(request: Request, exc: RequestValidationError) -> JSONResponse:
    detail = "; ".join(
        f"{'.'.join(str(item) for item in error['loc'])}: {error['msg']}"
        for error in exc.errors()
    )
    problem = ProblemDetail(
        type="https://media.local/problems/validation-error",
        title="Validation error",
        status=422,
        detail=detail,
        instance=str(request.url.path),
        request_id=getattr(request.state, "request_id", None),
    )
    return JSONResponse(problem.model_dump(mode="json"), status_code=422)


@app.exception_handler(QuotaExceeded)
async def quota_problem(request: Request, exc: QuotaExceeded) -> JSONResponse:
    problem = ProblemDetail(
        type="https://media.local/problems/tenant-quota-exceeded",
        title="Tenant quota exceeded",
        status=429,
        detail=str(exc),
        instance=str(request.url.path),
        request_id=getattr(request.state, "request_id", None),
    )
    return JSONResponse(
        problem.model_dump(mode="json"),
        status_code=429,
        headers={"Retry-After": "60"},
    )


def authorized_user(
    user: User = Depends(current_user), db: Session = Depends(get_db)
) -> User:
    """Apply durable tenant rate limits after successful authentication."""
    quota = ensure_quota(db, user.tenant_id)
    allowed, count = cache.allow_request(
        user.tenant_id, user.id, quota.max_requests_per_minute
    )
    if not allowed:
        RATE_LIMIT_REJECTIONS.labels(user.tenant_id).inc()
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"Per-minute tenant/user request quota exceeded ({count})",
            headers={"Retry-After": "60"},
        )
    return user


AuthorizedUser = Annotated[User, Depends(authorized_user)]
Database = Annotated[Session, Depends(get_db)]


def _asset_for_user(db: Session, user: User, asset_id: str) -> Asset:
    asset = db.get(Asset, asset_id)
    if asset is None or asset.tenant_id != user.tenant_id or asset.status == "deleted":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Asset not found")
    return asset


def _safe_filename(value: str) -> str:
    """Normalize an untrusted display filename for keys and response headers."""
    leaf = value.replace("\\", "/").rsplit("/", 1)[-1].strip()
    cleaned = re.sub(r"[^A-Za-z0-9._ ()-]", "_", leaf)[:255]
    return cleaned or "asset.bin"


def _assert_tenant_object_prefix(user: User, object_key: str) -> None:
    """Prevent shared storage credentials from registering another tenant's key."""
    if not object_key.startswith(f"{user.tenant_id}/"):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Object keys must use the authenticated tenant prefix",
        )


def _audit(
    db: Session,
    user: User,
    action: str,
    resource_type: str,
    resource_id: str | None,
    details: dict[str, Any] | None = None,
) -> None:
    db.add(
        AuditEvent(
            tenant_id=user.tenant_id,
            actor_user_id=user.id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            details=details or {},
        )
    )


def _outbox(
    db: Session,
    tenant_id: str,
    aggregate_type: str,
    aggregate_id: str,
    event_type: str,
    payload: dict[str, Any],
) -> None:
    db.add(
        OutboxEvent(
            tenant_id=tenant_id,
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            event_type=event_type,
            payload=payload,
        )
    )


def _create_pipeline(
    db: Session,
    user: User,
    source_asset_id: str,
    name: str,
    pipeline_type: str,
    parameters: dict[str, Any] | None = None,
) -> PipelineExecution:
    assert_pipeline_allowed(db, user.tenant_id)
    execution = PipelineExecution(
        tenant_id=user.tenant_id,
        source_asset_id=source_asset_id,
        name=name,
        pipeline_type=pipeline_type,
        parameters=parameters or {},
        status=JobStatus.QUEUED.value,
    )
    db.add(execution)
    db.flush()
    _audit(db, user, "pipeline.start", "pipeline_execution", execution.id)
    _outbox(
        db,
        user.tenant_id,
        "pipeline_execution",
        execution.id,
        "pipeline.queued",
        {
            "source_asset_id": source_asset_id,
            "pipeline_type": pipeline_type,
            "parameters": parameters or {},
        },
    )
    return execution


def _adaptive_part_size(size_bytes: int) -> int:
    """Choose a bounded multipart size while staying below S3's 10,000-part limit."""
    megabyte = 1024 * 1024
    if size_bytes <= 512 * megabyte:
        selected = 8 * megabyte
    elif size_bytes <= 2 * 1024 * megabyte:
        selected = 16 * megabyte
    elif size_bytes <= 5 * 1024 * megabyte:
        selected = 32 * megabyte
    else:
        selected = 64 * megabyte
    minimum_for_provider = math.ceil(size_bytes / 9_999 / megabyte) * megabyte
    return max(
        settings.upload_min_part_size_bytes,
        min(settings.upload_max_part_size_bytes, max(selected, minimum_for_provider)),
    )


def _enqueue_pipeline(execution: PipelineExecution, source: Asset | None = None) -> None:
    """Best-effort immediate dispatch; the outbox dispatcher guarantees recovery."""
    try:
        dispatch_execution(execution.id)
    except Exception:
        # The committed pipeline.queued outbox event remains unpublished and the
        # dispatcher retries after Redis/Celery recovers.
        return


def _cdn_eligible(asset: Asset) -> bool:
    """Return whether a hot immutable derivative should use the configured CDN."""
    return (
        bool(settings.cdn_base_url)
        and not bool((asset.metadata_json or {}).get("restricted_delivery"))
        and asset.asset_type in settings.cdn_asset_type_set
        and asset.size_bytes <= settings.cdn_max_asset_bytes
    )


def _cdn_url(asset: Asset) -> str:
    return f"{settings.cdn_base_url.rstrip('/')}/{quote(asset.object_key, safe='/')}"


def _delivery_cache_keys(tenant_id: str, asset_id: str) -> tuple[str, str, str]:
    return (
        f"asset:{tenant_id}:{asset_id}",
        f"preview:{tenant_id}:{asset_id}",
        f"download:{tenant_id}:{asset_id}",
    )


@app.get("/health/live", tags=["Operations"], summary="Process liveness probe")
def live() -> dict[str, str]:
    return {"status": "alive", "version": app.version}


@app.get("/health/ready", tags=["Operations"], summary="Dependency readiness probe")
def ready(db: Database) -> dict[str, Any]:
    components = {
        "postgresql": False,
        "redis": False,
        "opensearch": False,
        "object_storage": False,
    }
    try:
        db.execute(select(1))
        components["postgresql"] = True
        pending = int(
            db.scalar(
                select(func.count()).select_from(OutboxEvent).where(
                    OutboxEvent.published_at.is_(None)
                )
            )
            or 0
        )
        oldest = db.scalar(
            select(func.min(OutboxEvent.created_at)).where(
                OutboxEvent.published_at.is_(None)
            )
        )
        queued = int(
            db.scalar(
                select(func.count()).select_from(PipelineExecution).where(
                    PipelineExecution.status.in_([
                        JobStatus.QUEUED.value,
                        JobStatus.RETRYING.value,
                    ])
                )
            )
            or 0
        )
        OUTBOX_PENDING_EVENTS.set(pending)
        PIPELINE_QUEUED.set(queued)
        if oldest is None:
            OUTBOX_OLDEST_AGE_SECONDS.set(0)
        else:
            now = datetime.now(timezone.utc)
            if oldest.tzinfo is None:
                oldest = oldest.replace(tzinfo=timezone.utc)
            OUTBOX_OLDEST_AGE_SECONDS.set(max(0.0, (now - oldest).total_seconds()))
    except Exception:
        pass
    components["redis"] = cache.ping()
    components["opensearch"] = search_service.ping()
    components["object_storage"] = storage.ping()
    for dependency, healthy in components.items():
        DEPENDENCY_HEALTH.labels(dependency).set(1 if healthy else 0)
    # PostgreSQL is the only universal request-path dependency. Object storage,
    # Redis, and OpenSearch failures degrade individual capabilities without
    # removing metadata and lineage replicas from the load balancer.
    if not components["postgresql"]:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            f"Critical dependency unavailable: {components}",
        )
    return {
        "status": "ready",
        "mode": "normal" if all(components.values()) else "degraded",
        "components": components,
        "degraded_capabilities": [
            name for name, healthy in components.items()
            if not healthy and name != "postgresql"
        ],
    }


@app.get(
    f"{settings.api_prefix}/auth/setup/status",
    response_model=SetupStatus,
    tags=["Authentication"],
    summary="Check whether the first workspace must be created",
)
def setup_status(db: Database) -> SetupStatus:
    return SetupStatus(setup_required=db.scalar(select(func.count()).select_from(User)) == 0)


@app.post(
    f"{settings.api_prefix}/auth/setup",
    response_model=TokenResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Authentication"],
    summary="Create the first tenant workspace and administrator",
    responses={409: {"model": ProblemDetail}},
)
def setup_workspace(request: SetupRequest, db: Database) -> TokenResponse:
    # Serialize first-run setup across horizontally scaled API replicas.
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(730031)"))
    if int(db.scalar(select(func.count()).select_from(User)) or 0) > 0:
        raise HTTPException(status.HTTP_409_CONFLICT, "Application setup is already complete")
    tenant = Tenant(name=request.tenant_name.strip())
    db.add(tenant)
    db.flush()
    db.add(
        TenantQuota(
            tenant_id=tenant.id,
            max_storage_bytes=5 * 1024 * 1024 * 1024 * 1024,
            max_active_uploads=20,
            max_active_pipelines=10,
            max_requests_per_minute=settings.request_rate_limit_per_minute,
            max_upload_size_bytes=10 * 1024 * 1024 * 1024,
            max_frames_per_pipeline=settings.processing_max_frames_per_pipeline,
        )
    )
    user = User(
        tenant_id=tenant.id,
        email=request.admin_email,
        password_hash=hash_password(request.password),
        role="platform_admin",
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Workspace or administrator already exists") from exc
    db.refresh(user)
    return TokenResponse(
        access_token=create_access_token(user),
        expires_in_seconds=settings.jwt_expiration_hours * 3600,
    )


@app.get(
    f"{settings.api_prefix}/auth/me",
    response_model=CurrentUserOut,
    tags=["Authentication"],
    summary="Return the authenticated user and workspace",
)
def auth_me(user: AuthorizedUser, db: Database) -> CurrentUserOut:
    tenant = db.get(Tenant, user.tenant_id)
    return CurrentUserOut(
        id=user.id,
        email=user.email,
        role=user.role,
        tenant_id=user.tenant_id,
        tenant_name=tenant.name if tenant else "Workspace",
    )


@app.post(
    f"{settings.api_prefix}/auth/login",
    response_model=TokenResponse,
    tags=["Authentication"],
    summary="Authenticate a user",
    responses={401: {"model": ProblemDetail}},
)
def login(request: LoginRequest, db: Database) -> TokenResponse:
    user = db.scalar(select(User).where(User.email == request.email))
    if user is None or not verify_password(request.password, user.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid credentials")
    return TokenResponse(
        access_token=create_access_token(user),
        expires_in_seconds=settings.jwt_expiration_hours * 3600,
    )


def platform_administrator(user: AuthorizedUser) -> User:
    if user.role != "platform_admin":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Platform administrator role required")
    return user


PlatformAdministrator = Annotated[User, Depends(platform_administrator)]


def _tenant_admin_payload(db: Session, tenant: Tenant) -> TenantAdminOut:
    quota = ensure_quota(db, tenant.id)
    admin_email = db.scalar(
        select(User.email)
        .where(User.tenant_id == tenant.id, User.role.in_(["platform_admin", "admin"]))
        .order_by(User.email)
        .limit(1)
    )
    return TenantAdminOut(
        id=tenant.id,
        name=tenant.name,
        created_at=tenant.created_at,
        admin_email=admin_email,
        max_storage_bytes=quota.max_storage_bytes,
        max_active_uploads=quota.max_active_uploads,
        max_active_pipelines=quota.max_active_pipelines,
        max_requests_per_minute=quota.max_requests_per_minute,
        max_upload_size_bytes=quota.max_upload_size_bytes,
        max_frames_per_pipeline=quota.max_frames_per_pipeline,
    )


@app.get(
    f"{settings.api_prefix}/admin/tenants",
    response_model=list[TenantAdminOut],
    tags=["Administration"],
    summary="List isolated tenant workspaces and capacity budgets",
)
def list_tenants(_: PlatformAdministrator, db: Database) -> list[TenantAdminOut]:
    tenants = list(db.scalars(select(Tenant).order_by(Tenant.created_at, Tenant.id)))
    return [_tenant_admin_payload(db, tenant) for tenant in tenants]


@app.post(
    f"{settings.api_prefix}/admin/tenants",
    response_model=TenantAdminOut,
    status_code=status.HTTP_201_CREATED,
    tags=["Administration"],
    summary="Create a tenant workspace with its first administrator and quotas",
    responses={409: {"model": ProblemDetail}},
)
def create_tenant_workspace(
    request: TenantCreateRequest,
    platform_user: PlatformAdministrator,
    db: Database,
) -> TenantAdminOut:
    tenant = Tenant(name=request.name.strip())
    db.add(tenant)
    db.flush()
    db.add(
        TenantQuota(
            tenant_id=tenant.id,
            max_storage_bytes=request.max_storage_bytes,
            max_active_uploads=request.max_active_uploads,
            max_active_pipelines=request.max_active_pipelines,
            max_requests_per_minute=request.max_requests_per_minute,
            max_upload_size_bytes=request.max_upload_size_bytes,
            max_frames_per_pipeline=request.max_frames_per_pipeline,
        )
    )
    db.add(
        User(
            tenant_id=tenant.id,
            email=request.admin_email,
            password_hash=hash_password(request.admin_password),
            role="admin",
        )
    )
    _audit(
        db,
        platform_user,
        "tenant.create",
        "tenant",
        tenant.id,
        {"name": tenant.name, "admin_email": request.admin_email},
    )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Workspace name or administrator email already exists",
        ) from exc
    db.refresh(tenant)
    return _tenant_admin_payload(db, tenant)


@app.patch(
    f"{settings.api_prefix}/admin/tenants/{{tenant_id}}/quota",
    response_model=TenantAdminOut,
    tags=["Administration"],
    summary="Update a tenant capacity budget",
)
def update_tenant_quota(
    tenant_id: str,
    request: TenantQuotaUpdate,
    platform_user: PlatformAdministrator,
    db: Database,
) -> TenantAdminOut:
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Tenant not found")
    quota = ensure_quota(db, tenant_id)
    changes = request.model_dump(exclude_none=True)
    for field, value in changes.items():
        setattr(quota, field, value)
    _audit(db, platform_user, "tenant.quota.update", "tenant", tenant_id, changes)
    db.commit()
    db.refresh(tenant)
    return _tenant_admin_payload(db, tenant)


@app.get(
    f"{settings.api_prefix}/tenant/usage",
    response_model=TenantUsage,
    tags=["Tenancy"],
    summary="Inspect current usage against tenant quotas",
)
def tenant_usage(user: AuthorizedUser, db: Database) -> TenantUsage:
    return current_usage(db, user.tenant_id)


@app.post(
    f"{settings.api_prefix}/assets",
    response_model=AssetOut,
    status_code=status.HTTP_201_CREATED,
    tags=["Assets"],
    summary="Register an existing S3 object as a durable asset",
)
def create_asset(
    request: AssetCreate,
    user: AuthorizedUser,
    db: Database,
    idempotency_key: str | None = Header(
        default=None, alias="Idempotency-Key", max_length=200
    ),
) -> AssetOut | JSONResponse:
    operation = "POST:/api/v1/assets"
    if idempotency_key:
        record = db.scalar(
            select(IdempotencyRecord).where(
                IdempotencyRecord.tenant_id == user.tenant_id,
                IdempotencyRecord.operation == operation,
                IdempotencyRecord.idempotency_key == idempotency_key,
            )
        )
        if record:
            return JSONResponse(record.response_body, status_code=record.response_status)

    bucket = request.bucket or settings.s3_bucket
    _assert_tenant_object_prefix(user, request.object_key)
    provider_metadata: dict[str, Any] = {}
    if request.verify_storage:
        try:
            if not storage.object_exists(bucket, request.object_key):
                raise HTTPException(status.HTTP_409_CONFLICT, "Object does not exist")
            provider_metadata = storage.head(request.object_key, bucket)
        except (ClientError, BotoCoreError) as exc:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Object storage verification failed",
            ) from exc

    asset = Asset(
        tenant_id=user.tenant_id,
        asset_type=request.asset_type,
        media_type=request.media_type,
        filename=_safe_filename(request.filename),
        bucket=bucket,
        object_key=request.object_key,
        object_version=request.object_version or str(provider_metadata.get("version_id") or "v1"),
        size_bytes=int(provider_metadata.get("size_bytes") or request.size_bytes),
        checksum_sha256=request.checksum_sha256,
        etag=provider_metadata.get("etag"),
        status=AssetStatus.AVAILABLE.value,
        metadata_json=request.metadata,
    )
    db.add(asset)
    db.flush()
    _audit(db, user, "asset.register", "asset", asset.id)
    _outbox(
        db,
        user.tenant_id,
        "asset",
        asset.id,
        "asset.registered",
        {"asset_id": asset.id},
    )
    response = AssetOut.model_validate(asset).model_dump(mode="json")
    if idempotency_key:
        db.add(
            IdempotencyRecord(
                tenant_id=user.tenant_id,
                operation=operation,
                idempotency_key=idempotency_key,
                response_status=201,
                response_body=response,
            )
        )
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Asset object is already registered") from exc
    db.refresh(asset)
    try:
        search_service.index_asset(asset, refresh=True)
    except Exception:
        pass
    return AssetOut.model_validate(asset)


@app.get(
    f"{settings.api_prefix}/assets/{{asset_id}}",
    response_model=AssetOut,
    tags=["Assets"],
    summary="Fetch one asset by UUID",
)
def get_asset(asset_id: str, user: AuthorizedUser, db: Database) -> AssetOut:
    cached = cache.get_json(f"asset:{user.tenant_id}:{asset_id}")
    if cached:
        return AssetOut.model_validate(cached)
    asset = _asset_for_user(db, user, asset_id)
    result = AssetOut.model_validate(asset)
    cache.set_json(
        f"asset:{user.tenant_id}:{asset_id}", result.model_dump(mode="json")
    )
    return result


@app.patch(
    f"{settings.api_prefix}/assets/{{asset_id}}",
    response_model=AssetOut,
    tags=["Assets"],
    summary="Update mutable asset metadata or lifecycle status",
)
def update_asset(
    asset_id: str, request: AssetUpdate, user: AuthorizedUser, db: Database
) -> AssetOut:
    asset = _asset_for_user(db, user, asset_id)
    if request.metadata is not None:
        asset.metadata_json = request.metadata
    if request.status is not None:
        asset.status = request.status
        if request.status == "deleted":
            asset.deleted_at = utc_now()
    _audit(db, user, "asset.update", "asset", asset.id)
    _outbox(
        db,
        user.tenant_id,
        "asset",
        asset.id,
        "asset.updated",
        {"asset_id": asset.id},
    )
    db.commit()
    db.refresh(asset)
    cache.delete(*_delivery_cache_keys(user.tenant_id, asset.id))
    try:
        search_service.index_asset(asset, refresh=True)
    except Exception:
        pass
    return AssetOut.model_validate(asset)


@app.delete(
    f"{settings.api_prefix}/assets/{{asset_id}}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    response_model=None,
    tags=["Assets"],
    summary="Soft-delete an asset while preserving lineage and audit history",
)
def delete_asset(asset_id: str, user: AuthorizedUser, db: Database) -> Response:
    asset = _asset_for_user(db, user, asset_id)
    asset.status = AssetStatus.DELETED.value
    asset.deleted_at = utc_now()
    _audit(db, user, "asset.delete", "asset", asset.id)
    _outbox(db, user.tenant_id, "asset", asset.id, "asset.deleted", {"asset_id": asset.id})
    db.commit()
    cache.delete(*_delivery_cache_keys(user.tenant_id, asset.id))
    search_service.delete_asset(asset.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post(
    f"{settings.api_prefix}/assets/search",
    response_model=AssetSearchResponse,
    tags=["Assets"],
    summary="Search text, type, status, media type, and metadata with cursor pagination",
)
def search_assets(
    request: AssetSearchRequest, user: AuthorizedUser, db: Database
) -> AssetSearchResponse:
    return search_service.search(db, user, request)


@app.get(
    f"{settings.api_prefix}/assets/statistics/summary",
    response_model=AssetStatistics,
    tags=["Assets"],
    summary="Return tenant-scoped catalog composition",
)
def asset_statistics(user: AuthorizedUser, db: Database) -> AssetStatistics:
    filters = [Asset.tenant_id == user.tenant_id, Asset.status != "deleted"]
    status_rows = db.execute(
        select(Asset.status, func.count()).where(*filters).group_by(Asset.status)
    ).all()
    type_rows = db.execute(
        select(Asset.asset_type, func.count()).where(*filters).group_by(Asset.asset_type)
    ).all()
    total_bytes = int(
        db.scalar(select(func.coalesce(func.sum(Asset.size_bytes), 0)).where(*filters))
        or 0
    )
    by_status = {key: int(value) for key, value in status_rows}
    by_type = {key: int(value) for key, value in type_rows}
    return AssetStatistics(
        total=sum(by_type.values()),
        total_bytes=total_bytes,
        by_status=by_status,
        by_type=by_type,
    )


@app.get(
    f"{settings.api_prefix}/assets/{{asset_id}}/preview",
    response_model=PreviewResponse,
    tags=["Assets"],
    summary="Resolve the best available visual preview for an asset",
)
def preview_asset(asset_id: str, user: AuthorizedUser, db: Database) -> PreviewResponse:
    cache_key = f"preview:{user.tenant_id}:{asset_id}"
    cached = cache.get_json(cache_key)
    if cached:
        return PreviewResponse.model_validate(cached)
    try:
        preview = lineage_service.preferred_preview_asset(db, user, asset_id)
    except ValueError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    use_cdn = _cdn_eligible(preview)
    response = PreviewResponse(
        asset_id=asset_id,
        preview_asset_id=preview.id,
        media_type=preview.media_type,
        url=_cdn_url(preview) if use_cdn else storage.preview_url(preview.object_key, preview.bucket),
        expires_in_seconds=None if use_cdn else settings.presigned_download_ttl_seconds,
    )
    cache.set_json(cache_key, response.model_dump(mode="json"), ttl=300)
    return response


@app.get(
    f"{settings.api_prefix}/assets/{{asset_id}}/download",
    response_model=DeliveryResponse,
    tags=["Assets"],
    summary="Choose CDN, direct S3, or API proxy delivery according to asset policy",
)
def download_asset(asset_id: str, user: AuthorizedUser, db: Database) -> DeliveryResponse:
    asset = _asset_for_user(db, user, asset_id)
    if asset.status != AssetStatus.AVAILABLE.value:
        raise HTTPException(status.HTTP_409_CONFLICT, "Asset is not currently available")
    cache_key = f"download:{user.tenant_id}:{asset.id}"
    cached = cache.get_json(cache_key)
    if cached:
        return DeliveryResponse.model_validate(cached)

    force_proxy = bool((asset.metadata_json or {}).get("restricted_delivery"))
    if _cdn_eligible(asset):
        response = DeliveryResponse(
            delivery_mode="cdn",
            url=_cdn_url(asset),
            range_requests_supported=True,
            selected_for="immutable hot derivative selected by asset type and size",
        )
    elif force_proxy or (
        asset.size_bytes <= settings.proxy_delivery_max_bytes
        and asset.asset_type in {"thumbnail", "annotated_image", "derived_visualization"}
    ):
        response = DeliveryResponse(
            delivery_mode="proxy",
            url=f"{settings.api_prefix}/assets/{asset.id}/content",
            range_requests_supported=True,
            selected_for="small or policy-restricted asset",
        )
    else:
        response = DeliveryResponse(
            delivery_mode="presigned_url",
            url=storage.download_url(asset.object_key, asset.filename, asset.bucket),
            expires_in_seconds=settings.presigned_download_ttl_seconds,
            range_requests_supported=True,
            selected_for="large or bandwidth-intensive asset delivered directly from object storage",
        )
    DELIVERY_DECISIONS.labels(response.delivery_mode, asset.asset_type).inc()
    cache.set_json(cache_key, response.model_dump(mode="json"), ttl=120)
    return response


@app.get(
    f"{settings.api_prefix}/assets/{{asset_id}}/content",
    tags=["Assets"],
    summary="Proxy a small or restricted object with HTTP Range support",
)
def proxy_asset_content(
    asset_id: str,
    user: AuthorizedUser,
    db: Database,
    range_header: str | None = Header(default=None, alias="Range"),
) -> StreamingResponse:
    asset = _asset_for_user(db, user, asset_id)
    if asset.status != AssetStatus.AVAILABLE.value:
        raise HTTPException(status.HTTP_409_CONFLICT, "Asset is not available")
    if (
        asset.size_bytes > settings.proxy_delivery_max_bytes
        and not (asset.metadata_json or {}).get("restricted_delivery")
    ):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Large unrestricted assets must use direct object delivery",
        )
    try:
        response = storage.get_object(asset.object_key, range_header, asset.bucket)
    except (ClientError, BotoCoreError) as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Object storage read failed"
        ) from exc
    body = response["Body"]
    restricted = bool((asset.metadata_json or {}).get("restricted_delivery"))
    headers = {
        "Accept-Ranges": "bytes",
        "ETag": str(response.get("ETag", "")),
        "Content-Length": str(response.get("ContentLength", asset.size_bytes)),
        "Content-Disposition": f'inline; filename="{asset.filename.replace(chr(34), "")}"',
        "Cache-Control": (
            settings.private_cache_control
            if restricted
            else settings.immutable_cache_control
        ),
    }
    if response.get("ContentRange"):
        headers["Content-Range"] = response["ContentRange"]
    return StreamingResponse(
        body.iter_chunks(chunk_size=1024 * 1024),
        status_code=status.HTTP_206_PARTIAL_CONTENT if range_header else status.HTTP_200_OK,
        media_type=asset.media_type,
        headers=headers,
    )


@app.post(
    f"{settings.api_prefix}/uploads",
    response_model=UploadCreateResponse,
    status_code=status.HTTP_201_CREATED,
    tags=["Uploads"],
    summary="Create a resumable direct multipart upload",
)
def create_upload(
    request: UploadCreate, user: AuthorizedUser, db: Database
) -> UploadCreateResponse:
    assert_upload_allowed(db, user.tenant_id, request.size_bytes)
    filename = _safe_filename(request.filename)
    key = f"{user.tenant_id}/uploads/{uuid.uuid4()}/{filename}"
    asset = Asset(
        tenant_id=user.tenant_id,
        asset_type=request.asset_type,
        media_type=request.media_type,
        filename=filename,
        bucket=settings.s3_bucket,
        object_key=key,
        object_version="v1",
        size_bytes=request.size_bytes,
        status=AssetStatus.UPLOADING.value,
        metadata_json=request.metadata,
    )
    db.add(asset)
    db.flush()
    try:
        provider_upload_id = storage.start_multipart_upload(
            key,
            request.media_type,
            cache_control=settings.private_cache_control,
            metadata={"tenant-id": user.tenant_id, "asset-type": request.asset_type},
        )
    except (ClientError, BotoCoreError) as exc:
        db.rollback()
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Object storage upload creation failed",
        ) from exc
    part_size_bytes = _adaptive_part_size(request.size_bytes)
    total_parts = math.ceil(request.size_bytes / part_size_bytes)
    upload = UploadSession(
        tenant_id=user.tenant_id,
        asset_id=asset.id,
        provider_upload_id=provider_upload_id,
        processing_profile=request.processing_profile,
        processed_clip_mode=request.processed_clip_mode,
        frame_extraction_mode=request.frame_extraction_mode,
        frame_interval_seconds=request.frame_interval_seconds,
        part_size_bytes=part_size_bytes,
        total_parts=total_parts,
    )
    db.add(upload)
    db.flush()
    _audit(db, user, "upload.create", "upload", upload.id, {"asset_id": asset.id})
    db.commit()
    db.refresh(upload)
    initial_numbers = list(
        range(1, min(total_parts, settings.upload_url_batch_size) + 1)
    )
    return UploadCreateResponse(
        **_upload_session_payload(db, upload, asset),
        parts=[
            {
                "part_number": number,
                "url": storage.part_url(key, provider_upload_id, number),
            }
            for number in initial_numbers
        ],
    )


def _upload_session_payload(
    db: Session, upload: UploadSession, asset: Asset
) -> dict[str, Any]:
    completed = list(
        db.scalars(
            select(UploadPartRecord)
            .where(UploadPartRecord.upload_id == upload.id)
            .order_by(UploadPartRecord.part_number)
        )
    )
    progress = int(len(completed) / max(upload.total_parts, 1) * 100)
    return {
        "upload_id": upload.id,
        "asset_id": asset.id,
        "filename": asset.filename,
        "media_type": asset.media_type,
        "asset_type": asset.asset_type,
        "status": upload.status,
        "processing_profile": upload.processing_profile,
        "processed_clip_mode": upload.processed_clip_mode,
        "frame_extraction_mode": upload.frame_extraction_mode,
        "frame_interval_seconds": upload.frame_interval_seconds,
        "part_size_bytes": upload.part_size_bytes,
        "total_parts": upload.total_parts,
        "completed_parts": [
            UploadPart(
                PartNumber=part.part_number,
                ETag=part.etag,
                size_bytes=part.size_bytes,
            )
            for part in completed
        ],
        "progress_percent": progress,
        "created_at": upload.created_at,
        "updated_at": upload.updated_at,
    }


def _persist_completed_upload(
    user: User,
    upload_id: str,
    provider: dict[str, Any],
) -> UploadCompleteResponse:
    """Atomically persist a provider-completed object and enqueue processing.

    This helper is reusable by the normal completion path and the reconciliation
    path used when an earlier request reached S3 but did not finish its database
    transaction.
    """
    execution: PipelineExecution | None = None
    with SessionLocal() as final_db:
        final_upload = final_db.get(UploadSession, upload_id)
        if final_upload is None or final_upload.tenant_id != user.tenant_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Upload not found")
        final_asset = final_db.get(Asset, final_upload.asset_id)
        if final_asset is None or final_asset.tenant_id != user.tenant_id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Asset not found")

        if final_upload.status == "completed":
            execution = final_db.scalar(
                select(PipelineExecution)
                .where(PipelineExecution.source_asset_id == final_asset.id)
                .order_by(PipelineExecution.created_at.desc())
            )
            return UploadCompleteResponse(
                asset=AssetOut.model_validate(final_asset),
                pipeline_execution=(
                    PipelineExecutionOut.model_validate(execution)
                    if execution
                    else None
                ),
            )

        final_upload.status = "completed"
        final_upload.completed_at = utc_now()
        final_asset.status = AssetStatus.AVAILABLE.value
        final_asset.size_bytes = int(provider.get("size_bytes") or final_asset.size_bytes)
        final_asset.etag = provider.get("etag")
        final_asset.object_version = str(provider.get("version_id") or "v1")
        _audit(
            final_db,
            user,
            "upload.complete",
            "upload",
            final_upload.id,
            {"asset_id": final_asset.id},
        )
        if final_upload.processing_profile != "upload_only":
            pipeline_type = (
                "thumbnail_only"
                if final_upload.processing_profile == "thumbnail_only"
                else "standard_media_ingestion"
            )
            execution = _create_pipeline(
                final_db,
                user,
                final_asset.id,
                f"Process {final_asset.filename}",
                pipeline_type,
                {
                    "processed_clip_mode": final_upload.processed_clip_mode,
                    "frame_extraction_mode": final_upload.frame_extraction_mode,
                    "frame_interval_seconds": final_upload.frame_interval_seconds,
                },
            )
        else:
            _outbox(
                final_db,
                user.tenant_id,
                "asset",
                final_asset.id,
                "asset.available",
                {"asset_id": final_asset.id},
            )
        final_db.commit()
        final_db.refresh(final_asset)
        if execution:
            final_db.refresh(execution)
        asset_response = AssetOut.model_validate(final_asset)
        execution_response = (
            PipelineExecutionOut.model_validate(execution) if execution else None
        )
        asset_id = final_asset.id
        asset_type = final_asset.asset_type

    UPLOAD_BYTES.labels(asset_type).inc(asset_response.size_bytes)
    cache.delete(*_delivery_cache_keys(user.tenant_id, asset_id))
    if execution:
        _enqueue_pipeline(execution)
    else:
        try:
            with SessionLocal() as index_db:
                indexed = index_db.get(Asset, asset_id)
                if indexed:
                    search_service.index_asset(indexed, refresh=True)
        except Exception:
            pass
    return UploadCompleteResponse(
        asset=asset_response,
        pipeline_execution=execution_response,
    )


@app.get(
    f"{settings.api_prefix}/uploads/{{upload_id}}",
    response_model=UploadSessionOut,
    tags=["Uploads"],
    summary="Inspect resumable upload state and completed parts",
)
def get_upload(upload_id: str, user: AuthorizedUser, db: Database) -> UploadSessionOut:
    upload = db.get(UploadSession, upload_id)
    if upload is None or upload.tenant_id != user.tenant_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Upload not found")
    asset = _asset_for_user(db, user, upload.asset_id)
    return UploadSessionOut(**_upload_session_payload(db, upload, asset))


@app.post(
    f"{settings.api_prefix}/uploads/{{upload_id}}/part-urls",
    tags=["Uploads"],
    summary="Refresh presigned URLs for selected missing parts",
)
def refresh_part_urls(
    upload_id: str,
    request: UploadPartRequest,
    user: AuthorizedUser,
    db: Database,
) -> dict[str, Any]:
    upload = db.get(UploadSession, upload_id)
    if upload is None or upload.tenant_id != user.tenant_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Upload not found")
    if upload.status not in {"active", "paused"}:
        raise HTTPException(status.HTTP_409_CONFLICT, "Upload is not resumable")
    asset = _asset_for_user(db, user, upload.asset_id)
    completed_numbers = set(
        db.scalars(
            select(UploadPartRecord.part_number).where(
                UploadPartRecord.upload_id == upload.id
            )
        )
    )
    invalid = [
        number
        for number in request.part_numbers
        if number < 1 or number > upload.total_parts
    ]
    if invalid:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"Invalid parts: {invalid}")
    return {
        "parts": [
            {
                "part_number": number,
                "url": storage.part_url(
                    asset.object_key, upload.provider_upload_id, number
                ),
            }
            for number in request.part_numbers
            if number not in completed_numbers
        ]
    }


@app.put(
    f"{settings.api_prefix}/uploads/{{upload_id}}/parts/{{part_number}}",
    response_model=UploadPart,
    tags=["Uploads"],
    summary="Persist one completed part ETag for refresh-safe resume",
)
def record_upload_part(
    upload_id: str,
    part_number: int,
    request: UploadPartComplete,
    user: AuthorizedUser,
    db: Database,
) -> UploadPart:
    upload = db.get(UploadSession, upload_id)
    if upload is None or upload.tenant_id != user.tenant_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Upload not found")
    if upload.status not in {"active", "paused"}:
        raise HTTPException(status.HTTP_409_CONFLICT, "Upload no longer accepts parts")
    if part_number < 1 or part_number > upload.total_parts:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Invalid part number")
    record = db.scalar(
        select(UploadPartRecord).where(
            UploadPartRecord.upload_id == upload.id,
            UploadPartRecord.part_number == part_number,
        )
    )
    if record is None:
        record = UploadPartRecord(
            upload_id=upload.id,
            part_number=part_number,
            etag=request.etag.strip('"'),
            size_bytes=request.size_bytes,
        )
        db.add(record)
    else:
        record.etag = request.etag.strip('"')
        record.size_bytes = request.size_bytes
    upload.updated_at = utc_now()
    db.commit()
    return UploadPart(
        PartNumber=record.part_number,
        ETag=record.etag,
        size_bytes=record.size_bytes,
    )


@app.post(
    f"{settings.api_prefix}/uploads/{{upload_id}}/pause",
    response_model=UploadSessionOut,
    tags=["Uploads"],
    summary="Pause client-side part scheduling while retaining provider state",
)
def pause_upload(upload_id: str, user: AuthorizedUser, db: Database) -> UploadSessionOut:
    upload = db.get(UploadSession, upload_id)
    if upload is None or upload.tenant_id != user.tenant_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Upload not found")
    if upload.status == "active":
        upload.status = "paused"
        db.commit()
    asset = _asset_for_user(db, user, upload.asset_id)
    return UploadSessionOut(**_upload_session_payload(db, upload, asset))


@app.post(
    f"{settings.api_prefix}/uploads/{{upload_id}}/resume",
    response_model=UploadSessionOut,
    tags=["Uploads"],
    summary="Resume a paused multipart upload",
)
def resume_upload(upload_id: str, user: AuthorizedUser, db: Database) -> UploadSessionOut:
    upload = db.get(UploadSession, upload_id)
    if upload is None or upload.tenant_id != user.tenant_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Upload not found")
    if upload.status == "paused":
        upload.status = "active"
        db.commit()
    elif upload.status != "active":
        raise HTTPException(status.HTTP_409_CONFLICT, "Upload cannot be resumed")
    asset = _asset_for_user(db, user, upload.asset_id)
    return UploadSessionOut(**_upload_session_payload(db, upload, asset))


@app.post(
    f"{settings.api_prefix}/uploads/{{upload_id}}/complete",
    response_model=UploadCompleteResponse,
    tags=["Uploads"],
    summary="Finalize an upload and automatically start real media processing",
)
def complete_upload(
    upload_id: str,
    request: UploadComplete,
    user: AuthorizedUser,
    db: Database,
) -> UploadCompleteResponse:
    upload = db.get(UploadSession, upload_id)
    if upload is None or upload.tenant_id != user.tenant_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Upload not found")
    asset = _asset_for_user(db, user, upload.asset_id)
    if upload.status == "completed":
        execution = db.scalar(
            select(PipelineExecution)
            .where(PipelineExecution.source_asset_id == asset.id)
            .order_by(PipelineExecution.created_at.desc())
        )
        return UploadCompleteResponse(
            asset=AssetOut.model_validate(asset),
            pipeline_execution=(
                PipelineExecutionOut.model_validate(execution) if execution else None
            ),
        )
    if upload.status == "finalizing":
        try:
            provider = storage.head(asset.object_key, asset.bucket)
        except (ClientError, BotoCoreError) as exc:
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "Upload finalization is still in progress; retry shortly",
            ) from exc
        return _persist_completed_upload(user, upload.id, provider)
    if upload.status not in {"active", "paused"}:
        raise HTTPException(status.HTTP_409_CONFLICT, "Upload cannot be completed")

    if request.parts:
        for part in request.parts:
            existing = db.scalar(
                select(UploadPartRecord).where(
                    UploadPartRecord.upload_id == upload.id,
                    UploadPartRecord.part_number == part.part_number,
                )
            )
            if existing is None:
                db.add(
                    UploadPartRecord(
                        upload_id=upload.id,
                        part_number=part.part_number,
                        etag=part.etag.strip('"'),
                        size_bytes=part.size_bytes,
                    )
                )
    db.flush()
    records = list(
        db.scalars(
            select(UploadPartRecord)
            .where(UploadPartRecord.upload_id == upload.id)
            .order_by(UploadPartRecord.part_number)
        )
    )
    if len(records) != upload.total_parts:
        # Provider state is authoritative; reconcile in case the browser uploaded
        # a part but lost the API acknowledgement.
        try:
            provider_parts = storage.list_uploaded_parts(
                asset.object_key, upload.provider_upload_id
            )
        except (ClientError, BotoCoreError) as exc:
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Unable to reconcile uploaded parts",
            ) from exc
        for provider_part in provider_parts:
            if not any(item.part_number == provider_part["part_number"] for item in records):
                record = UploadPartRecord(
                    upload_id=upload.id,
                    part_number=provider_part["part_number"],
                    etag=provider_part["etag"],
                    size_bytes=provider_part["size_bytes"],
                )
                db.add(record)
                records.append(record)
        db.flush()
    if len(records) != upload.total_parts:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Upload is incomplete: {len(records)} of {upload.total_parts} parts recorded",
        )

    upload.status = "finalizing"
    asset.status = AssetStatus.VERIFYING.value
    db.commit()
    try:
        provider = storage.complete_multipart_upload(
            asset.object_key,
            upload.provider_upload_id,
            [
                {"PartNumber": part.part_number, "ETag": part.etag}
                for part in records
            ],
        )
    except (ClientError, BotoCoreError) as exc:
        # Completion may have succeeded at S3 even when the response was lost.
        # HEAD is the reconciliation source before reverting the durable state.
        try:
            provider = storage.head(asset.object_key, asset.bucket)
        except (ClientError, BotoCoreError):
            with SessionLocal() as recovery_db:
                recovery_upload = recovery_db.get(UploadSession, upload.id)
                recovery_asset = recovery_db.get(Asset, asset.id)
                if recovery_upload:
                    recovery_upload.status = "active"
                if recovery_asset:
                    recovery_asset.status = AssetStatus.UPLOADING.value
                recovery_db.commit()
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Object storage could not finalize the upload",
            ) from exc

    return _persist_completed_upload(user, upload.id, provider)


@app.delete(
    f"{settings.api_prefix}/uploads/{{upload_id}}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    response_model=None,
    tags=["Uploads"],
    summary="Abort an incomplete multipart upload",
)
def abort_upload(upload_id: str, user: AuthorizedUser, db: Database) -> Response:
    upload = db.get(UploadSession, upload_id)
    if upload is None or upload.tenant_id != user.tenant_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Upload not found")
    asset = _asset_for_user(db, user, upload.asset_id)
    if upload.status in {"active", "paused", "finalizing"}:
        try:
            storage.abort_multipart_upload(asset.object_key, upload.provider_upload_id)
        except (ClientError, BotoCoreError):
            pass
    upload.status = "aborted"
    asset.status = AssetStatus.FAILED.value
    _audit(db, user, "upload.abort", "upload", upload.id, {"asset_id": asset.id})
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post(
    f"{settings.api_prefix}/transformations",
    status_code=status.HTTP_201_CREATED,
    tags=["Lineage"],
    summary="Atomically record source assets, parameters, and derived outputs",
)
def create_transformation(
    request: TransformationCreate, user: AuthorizedUser, db: Database
) -> dict[str, Any]:
    input_ids = [item.asset_id for item in request.inputs]
    output_ids = [item.asset_id for item in request.outputs]
    assets = list(
        db.scalars(
            select(Asset).where(
                Asset.id.in_(set(input_ids + output_ids)),
                Asset.tenant_id == user.tenant_id,
                Asset.status != "deleted",
            )
        )
    )
    if len({asset.id for asset in assets}) != len(set(input_ids + output_ids)):
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, "One or more assets were not found"
        )
    try:
        if lineage_service.would_create_cycle(db, user, input_ids, output_ids):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                "Transformation would create a lineage cycle",
            )
    except ValueError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc

    transformation = Transformation(
        tenant_id=user.tenant_id,
        transformation_type=request.type,
        transformation_version=request.version,
        parameters=request.parameters,
        code_version=request.code_version,
        container_image=request.container_image,
        execution_id=request.execution_id,
    )
    db.add(transformation)
    db.flush()
    for item in request.inputs:
        db.add(
            TransformationInput(
                transformation_id=transformation.id,
                asset_id=item.asset_id,
                input_role=item.role,
                ordinal=item.ordinal,
            )
        )
    for item in request.outputs:
        db.add(
            TransformationOutput(
                transformation_id=transformation.id,
                asset_id=item.asset_id,
                output_role=item.role,
                ordinal=item.ordinal,
            )
        )
    _audit(db, user, "transformation.create", "transformation", transformation.id)
    _outbox(
        db,
        user.tenant_id,
        "transformation",
        transformation.id,
        "transformation.registered",
        {"input_ids": input_ids, "output_ids": output_ids},
    )
    db.commit()
    cache.delete(
        *(
            key
            for asset_id in dict.fromkeys([*input_ids, *output_ids])
            for key in _delivery_cache_keys(user.tenant_id, asset_id)
        )
    )
    return {
        "id": transformation.id,
        "type": transformation.transformation_type,
        "version": transformation.transformation_version,
        "inputs": [item.model_dump() for item in request.inputs],
        "outputs": [item.model_dump() for item in request.outputs],
        "parameters": transformation.parameters,
    }


@app.get(
    f"{settings.api_prefix}/assets/{{asset_id}}/ancestors",
    response_model=list[LineageNode],
    tags=["Lineage"],
    summary="Traverse all upstream lineage ancestors",
)
def ancestors(
    asset_id: str,
    user: AuthorizedUser,
    db: Database,
    max_depth: int = Query(default=8, ge=1, le=64),
) -> list[LineageNode]:
    try:
        return lineage_service.ancestors(db, user, asset_id, max_depth)
    except ValueError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@app.get(
    f"{settings.api_prefix}/assets/{{asset_id}}/descendants",
    response_model=list[LineageNode],
    tags=["Lineage"],
    summary="Traverse all downstream lineage descendants",
)
def descendants(
    asset_id: str,
    user: AuthorizedUser,
    db: Database,
    max_depth: int = Query(default=8, ge=1, le=64),
) -> list[LineageNode]:
    try:
        return lineage_service.descendants(db, user, asset_id, max_depth)
    except ValueError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@app.get(
    f"{settings.api_prefix}/assets/{{asset_id}}/lineage",
    response_model=LineageGraph,
    tags=["Lineage"],
    summary="Return an interactive lineage subgraph with transformation edge details",
)
def lineage_graph(
    asset_id: str,
    user: AuthorizedUser,
    db: Database,
    max_depth: int = Query(default=8, ge=1, le=32),
) -> LineageGraph:
    try:
        return lineage_service.graph(db, user, asset_id, max_depth)
    except ValueError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc


@app.post(
    f"{settings.api_prefix}/pipeline-executions",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=PipelineExecutionOut,
    tags=["Pipelines"],
    summary="Start a real asynchronous media-processing pipeline",
)
def start_pipeline(
    request: PipelineCreate, user: AuthorizedUser, db: Database
) -> PipelineExecutionOut:
    source = _asset_for_user(db, user, request.source_asset_id)
    if source.status not in {
        AssetStatus.AVAILABLE.value,
        AssetStatus.FAILED.value,
        AssetStatus.VERIFYING.value,
    }:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"Asset status '{source.status}' cannot start processing",
        )
    execution = _create_pipeline(
        db,
        user,
        request.source_asset_id,
        request.name,
        request.pipeline_type,
        {
            "processed_clip_mode": request.processed_clip_mode,
            "frame_extraction_mode": request.frame_extraction_mode,
            "frame_interval_seconds": request.frame_interval_seconds,
        },
    )
    db.commit()
    db.refresh(execution)
    _enqueue_pipeline(execution, source)
    return PipelineExecutionOut.model_validate(execution)


@app.get(
    f"{settings.api_prefix}/pipeline-executions",
    response_model=list[PipelineExecutionOut],
    tags=["Pipelines"],
    summary="List recent tenant pipeline executions",
)
def list_pipelines(
    user: AuthorizedUser,
    db: Database,
    limit: int = Query(default=100, ge=1, le=500),
) -> list[PipelineExecutionOut]:
    rows = list(
        db.scalars(
            select(PipelineExecution)
            .where(PipelineExecution.tenant_id == user.tenant_id)
            .order_by(PipelineExecution.created_at.desc())
            .limit(limit)
        )
    )
    return [PipelineExecutionOut.model_validate(row) for row in rows]


@app.get(
    f"{settings.api_prefix}/pipeline-executions/{{execution_id}}",
    response_model=PipelineDetail,
    tags=["Pipelines"],
    summary="Inspect one execution, stage attempts, and real derived outputs",
)
def get_pipeline(
    execution_id: str, user: AuthorizedUser, db: Database
) -> PipelineDetail:
    execution = db.get(PipelineExecution, execution_id)
    if execution is None or execution.tenant_id != user.tenant_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Pipeline execution not found")
    jobs = list(
        db.scalars(
            select(ProcessingJob)
            .where(ProcessingJob.execution_id == execution.id)
            .order_by(ProcessingJob.created_at)
        )
    )
    derived_ids = list(
        db.scalars(
            select(TransformationOutput.asset_id)
            .join(
                Transformation,
                Transformation.id == TransformationOutput.transformation_id,
            )
            .where(
                Transformation.execution_id == execution.id,
                Transformation.tenant_id == user.tenant_id,
            )
        )
    )
    derived_assets = (
        list(
            db.scalars(
                select(Asset)
                .where(Asset.id.in_(derived_ids), Asset.status != "deleted")
                .order_by(Asset.created_at)
            )
        )
        if derived_ids
        else []
    )
    return PipelineDetail(
        execution=PipelineExecutionOut.model_validate(execution),
        jobs=[ProcessingJobOut.model_validate(job) for job in jobs],
        derived_assets=[AssetOut.model_validate(asset) for asset in derived_assets],
    )


@app.post(
    f"{settings.api_prefix}/pipeline-executions/{{execution_id}}/cancel",
    response_model=PipelineExecutionOut,
    tags=["Pipelines"],
    summary="Request cancellation at the next safe processing checkpoint",
)
def cancel_pipeline(
    execution_id: str, user: AuthorizedUser, db: Database
) -> PipelineExecutionOut:
    execution = db.get(PipelineExecution, execution_id)
    if execution is None or execution.tenant_id != user.tenant_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Pipeline execution not found")
    if execution.status in {
        JobStatus.COMPLETED.value,
        JobStatus.CANCELLED.value,
        JobStatus.FAILED.value,
    }:
        return PipelineExecutionOut.model_validate(execution)
    execution.cancel_requested = True
    _audit(db, user, "pipeline.cancel", "pipeline_execution", execution.id)
    db.commit()
    db.refresh(execution)
    return PipelineExecutionOut.model_validate(execution)


@app.post(
    f"{settings.api_prefix}/pipeline-executions/{{execution_id}}/retry",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=PipelineExecutionOut,
    tags=["Pipelines"],
    summary="Retry a failed or cancelled real processing execution",
)
def retry_pipeline(
    execution_id: str, user: AuthorizedUser, db: Database
) -> PipelineExecutionOut:
    execution = db.get(PipelineExecution, execution_id)
    if execution is None or execution.tenant_id != user.tenant_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Pipeline execution not found")
    if execution.status not in {
        JobStatus.FAILED.value,
        JobStatus.CANCELLED.value,
    }:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Only failed or cancelled executions can be retried",
        )
    assert_pipeline_allowed(db, user.tenant_id)
    execution.status = JobStatus.QUEUED.value
    execution.current_stage = None
    execution.progress = 0
    execution.cancel_requested = False
    execution.started_at = None
    execution.completed_at = None
    execution.error_message = None
    _audit(db, user, "pipeline.retry", "pipeline_execution", execution.id)
    _outbox(
        db,
        user.tenant_id,
        "pipeline_execution",
        execution.id,
        "pipeline.queued",
        {
            "source_asset_id": execution.source_asset_id,
            "pipeline_type": execution.pipeline_type,
            "parameters": execution.parameters or {},
            "reason": "manual_retry",
        },
    )
    db.commit()
    db.refresh(execution)
    source = db.get(Asset, execution.source_asset_id) if execution.source_asset_id else None
    _enqueue_pipeline(execution, source)
    return PipelineExecutionOut.model_validate(execution)


@app.get(
    f"{settings.api_prefix}/pipeline-summary",
    response_model=PipelineSummary,
    tags=["Pipelines"],
    summary="Return aggregate pipeline and worker dashboard metrics",
)
def pipeline_summary(user: AuthorizedUser, db: Database) -> PipelineSummary:
    rows = db.execute(
        select(PipelineExecution.status, func.count())
        .where(PipelineExecution.tenant_id == user.tenant_id)
        .group_by(PipelineExecution.status)
    ).all()
    counts = {key: int(value) for key, value in rows}
    hour_ago = datetime.now(timezone.utc) - timedelta(hours=1)
    events = int(
        db.scalar(
            select(func.count())
            .select_from(JobEvent)
            .where(
                JobEvent.tenant_id == user.tenant_id,
                JobEvent.occurred_at >= hour_ago,
            )
        )
        or 0
    )
    completed_rows = list(
        db.scalars(
            select(PipelineExecution).where(
                PipelineExecution.tenant_id == user.tenant_id,
                PipelineExecution.status == JobStatus.COMPLETED.value,
                PipelineExecution.completed_at.is_not(None),
                PipelineExecution.started_at.is_not(None),
            )
        )
    )
    durations = [
        (item.completed_at - item.started_at).total_seconds()
        for item in completed_rows
        if item.completed_at and item.started_at
    ]
    throughput = sum(
        1
        for item in completed_rows
        if item.completed_at and item.completed_at >= hour_ago
    )
    return PipelineSummary(
        running=counts.get("running", 0),
        queued=counts.get("queued", 0),
        completed=counts.get("completed", 0),
        failed=counts.get("failed", 0),
        cancelled=counts.get("cancelled", 0),
        events_last_hour=events,
        worker_concurrency=settings.worker_concurrency,
        average_duration_seconds=(
            round(sum(durations) / len(durations), 2) if durations else 0.0
        ),
        throughput_last_hour=throughput,
    )


@app.get(
    f"{settings.api_prefix}/pipeline-events",
    tags=["Pipelines"],
    summary="Fetch persisted events for reconnect, audit, and timeline rendering",
)
def list_pipeline_events(
    user: AuthorizedUser,
    db: Database,
    after_id: int = Query(default=0, ge=0),
    execution_id: str | None = Query(default=None),
    limit: int = Query(default=200, ge=1, le=1000),
) -> list[dict[str, Any]]:
    query = select(JobEvent).where(
        JobEvent.tenant_id == user.tenant_id, JobEvent.id > after_id
    )
    if execution_id:
        query = query.where(JobEvent.execution_id == execution_id)
    rows = list(db.scalars(query.order_by(JobEvent.id).limit(limit)))
    return [_event_payload(event) for event in rows]


def _event_payload(event: JobEvent) -> dict[str, Any]:
    return {
        "id": event.id,
        "execution_id": event.execution_id,
        "job_id": event.job_id,
        "type": event.event_type,
        "occurred_at": event.occurred_at.isoformat(),
        **event.payload,
    }


@app.get(
    f"{settings.api_prefix}/pipeline-events/stream",
    tags=["Pipelines"],
    summary="Stream tenant-scoped durable pipeline progress with SSE",
    description=(
        "Reconnect with `last_event_id`. An optional `execution_id` narrows the stream. "
        "The frontend uses authenticated Fetch streaming because native EventSource "
        "cannot attach a bearer token."
    ),
)
def stream_pipeline_events(
    user: AuthorizedUser,
    last_event_id: int = Query(default=0, ge=0),
    execution_id: str | None = Query(default=None),
) -> StreamingResponse:
    async def event_generator():
        cursor = last_event_id
        while True:
            with SessionLocal() as db:
                query = select(JobEvent).where(
                    JobEvent.tenant_id == user.tenant_id,
                    JobEvent.id > cursor,
                )
                if execution_id:
                    query = query.where(JobEvent.execution_id == execution_id)
                rows = list(db.scalars(query.order_by(JobEvent.id).limit(200)))
                for event in rows:
                    cursor = event.id
                    payload = json.dumps(
                        _event_payload(event), separators=(",", ":"), default=str
                    )
                    yield (
                        f"id: {event.id}\n"
                        f"event: {event.event_type}\n"
                        f"data: {payload}\n\n"
                    )
            yield ": keep-alive\n\n"
            await asyncio.sleep(1)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
