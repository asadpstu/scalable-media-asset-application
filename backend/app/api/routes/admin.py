"""Platform administration: workspaces, quotas and tenant enforcement."""
from __future__ import annotations

from fastapi import APIRouter, Header, Response, status

from app.api.deps import Database, PlatformAdmin
from app.infra.cache import get_cache
from app.schemas import (
    EnforcementRequest,
    EnforcementResult,
    ProblemDetail,
    TenantAdminOut,
    TenantCreateRequest,
    TenantQuotaUpdate,
    UserActiveUpdate,
    UserAdminOut,
)
from app.services import sessions, tenancy

router = APIRouter(prefix="/admin", tags=["Administration"])


@router.get("/tenants", response_model=list[TenantAdminOut], summary="List workspaces, budgets and enforcement state")
def list_tenants(_: PlatformAdmin, db: Database) -> list[TenantAdminOut]:
    return tenancy.list_tenants(db)


@router.post("/tenants", response_model=TenantAdminOut, status_code=status.HTTP_201_CREATED,
             summary="Create a workspace with its first administrator and quotas", responses={409: {"model": ProblemDetail}})
def create_tenant(request: TenantCreateRequest, admin: PlatformAdmin, db: Database, response: Response) -> TenantAdminOut:
    tenant = tenancy.create_tenant(db, admin, request)
    response.headers["Location"] = f"/api/v1/admin/tenants/{tenant.id}"
    return tenant


@router.get("/tenants/{tenant_id}", response_model=TenantAdminOut, summary="One workspace with its budget and state",
            responses={404: {"model": ProblemDetail}})
def get_tenant(tenant_id: str, _: PlatformAdmin, db: Database, response: Response) -> TenantAdminOut:
    tenant = tenancy.get_tenant(db, tenant_id)
    response.headers["ETag"] = tenant.entity_tag
    return tenant


@router.patch("/tenants/{tenant_id}/quota", response_model=TenantAdminOut, summary="Update a tenant capacity budget",
              responses={412: {"model": ProblemDetail, "description": "If-Match did not match: re-read and retry"}})
def update_quota(tenant_id: str, request: TenantQuotaUpdate, admin: PlatformAdmin, db: Database, response: Response,
                 if_match: str | None = Header(default=None, alias="If-Match", max_length=500)) -> TenantAdminOut:
    tenant = tenancy.update_quota(db, admin, tenant_id, request, if_match)
    response.headers["ETag"] = tenant.entity_tag
    return tenant


@router.post("/tenants/{tenant_id}/enforcement", response_model=EnforcementResult,
             summary="Throttle, suspend (terminating only this tenant's running media processes) or restore a tenant")
def enforce(tenant_id: str, request: EnforcementRequest, admin: PlatformAdmin, db: Database) -> EnforcementResult:
    row, cancelled = tenancy.apply_enforcement(
        db, tenant_id, request.action, reason=request.reason, actor=f"user:{admin.email}", actor_user_id=admin.user_id,
        duration_seconds=request.duration_seconds, terminate_workloads=request.terminate_workloads,
    )
    db.commit()
    get_cache().delete(f"limits:{tenant_id}")
    return EnforcementResult(tenant_id=tenant_id, enforcement=tenancy.enforcement_out(row),
                             cancelled_executions=cancelled, termination_requests=cancelled)


@router.get("/tenants/{tenant_id}/users", response_model=list[UserAdminOut], summary="Users of one workspace")
def list_users(tenant_id: str, _: PlatformAdmin, db: Database) -> list[UserAdminOut]:
    return [UserAdminOut.model_validate(user) for user in sessions.list_users(db, tenant_id)]


@router.patch("/users/{user_id}", response_model=UserAdminOut,
              summary="Enable or disable a user; disabling revokes every token at once",
              responses={403: {"model": ProblemDetail}, 404: {"model": ProblemDetail}})
def set_user_active(user_id: str, request: UserActiveUpdate, admin: PlatformAdmin, db: Database) -> UserAdminOut:
    return UserAdminOut.model_validate(sessions.set_user_active(db, admin.user_id, user_id, request.is_active))
