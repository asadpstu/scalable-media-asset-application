"""Tenant self-service usage view."""
from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import CurrentPrincipal, Database
from app.schemas import TenantUsageOut
from app.services import tenancy

router = APIRouter(prefix="/tenant", tags=["Tenancy"])


@router.get("/usage", response_model=TenantUsageOut, summary="Usage against tenant quotas and enforcement state")
def usage(principal: CurrentPrincipal, db: Database) -> TenantUsageOut:
    result = tenancy.usage_summary(db, principal.tenant_id)
    db.commit()
    return result
