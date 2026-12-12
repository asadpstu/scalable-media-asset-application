"""HTTP routers grouped by bounded context."""
from fastapi import APIRouter

from . import admin, assets, auth, health, lineage, pipelines, system, tenancy, uploads

api_router = APIRouter()
for module in (auth, admin, tenancy, assets, uploads, lineage, pipelines, system):
    api_router.include_router(module.router)
api_router.include_router(assets.statistics_router)

health_router = health.router

__all__ = ["api_router", "health_router"]
