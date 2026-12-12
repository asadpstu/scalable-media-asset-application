"""Workspace setup and authentication."""
from __future__ import annotations

from fastapi import APIRouter, Request, status

from app.api.deps import CurrentPrincipal, Database
from app.models import Tenant
from app.schemas import CurrentUserOut, LoginRequest, ProblemDetail, SetupRequest, SetupStatus, TokenResponse
from app.services import auth

router = APIRouter(prefix="/auth", tags=["Authentication"])


@router.get("/setup/status", response_model=SetupStatus, summary="Whether the first workspace must be created")
def setup_status(db: Database) -> SetupStatus:
    return SetupStatus(setup_required=auth.setup_required(db))


@router.post("/setup", response_model=TokenResponse, status_code=status.HTTP_201_CREATED,
             summary="Create the first tenant workspace and administrator", responses={409: {"model": ProblemDetail}})
def setup(request: SetupRequest, db: Database) -> TokenResponse:
    return auth.setup_workspace(db, request)


@router.post("/login", response_model=TokenResponse, summary="Authenticate a user",
             responses={401: {"model": ProblemDetail}, 429: {"model": ProblemDetail}})
def login(body: LoginRequest, request: Request, db: Database) -> TokenResponse:
    client_ip = request.client.host if request.client else "unknown"
    return auth.login(db, body.email, body.password, client_ip)


@router.get("/me", response_model=CurrentUserOut, summary="The authenticated user and workspace")
def me(principal: CurrentPrincipal, db: Database) -> CurrentUserOut:
    tenant = db.get(Tenant, principal.tenant_id)
    return CurrentUserOut(id=principal.user_id, email=principal.email, role=principal.role,
                          tenant_id=principal.tenant_id, tenant_name=tenant.name if tenant else "Workspace")
