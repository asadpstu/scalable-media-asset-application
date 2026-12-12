"""Workspace setup, authentication and the token lifecycle.

Browsers get the refresh token as an ``HttpOnly; Secure; SameSite=Strict`` cookie
scoped to ``/api/v1/auth``, so page scripts can never read it. Cookie-authenticated
calls (``/refresh``) additionally require the ``X-Requested-With`` header: a
cross-site page cannot set it without a CORS preflight that the origin allow-list
refuses, so the cookie cannot be used by forged requests (CSRF). API clients that
send ``X-Token-Transport: body`` receive and present the refresh token in JSON.
"""
from __future__ import annotations

from fastapi import APIRouter, Header, Request, Response, status

from app.api.deps import CurrentPrincipal, Database
from app.core.config import get_settings
from app.core.errors import Forbidden, Unauthorized
from app.core.security import decode_access_token
from app.models import Tenant
from app.schemas import (
    CurrentUserOut,
    LoginRequest,
    PasswordChangeRequest,
    ProblemDetail,
    RefreshRequest,
    SessionOut,
    SetupRequest,
    SetupStatus,
    TokenResponse,
)
from app.services import auth, sessions
from app.services.sessions import IssuedTokens

router = APIRouter(prefix="/auth", tags=["Authentication"])
COOKIE_PATH = "/api/v1/auth"
CSRF_HEADER = "X-Requested-With"


def _client(request: Request) -> tuple[str, str | None]:
    return (request.client.host if request.client else "unknown"), request.headers.get("user-agent")


def _body_transport(request: Request) -> bool:
    return request.headers.get("x-token-transport", "").lower() == "body"


def _respond(issued: IssuedTokens, request: Request, response: Response) -> TokenResponse:
    settings = get_settings()
    body = TokenResponse(access_token=issued.access_token, expires_in_seconds=issued.expires_in_seconds,
                         session_id=issued.session_id, refresh_expires_in_seconds=issued.refresh_expires_in_seconds)
    if _body_transport(request):
        body.refresh_token = issued.refresh_token
    else:
        response.set_cookie(settings.auth_cookie_name, issued.refresh_token, max_age=issued.refresh_expires_in_seconds,
                            path=COOKIE_PATH, httponly=True, secure=settings.auth_cookie_secure, samesite="strict")
    response.headers["Cache-Control"] = "no-store"
    return body


def _clear_cookie(response: Response) -> None:
    settings = get_settings()
    response.delete_cookie(settings.auth_cookie_name, path=COOKIE_PATH, httponly=True,
                           secure=settings.auth_cookie_secure, samesite="strict")


@router.get("/setup/status", response_model=SetupStatus, summary="Whether the first workspace must be created")
def setup_status(db: Database) -> SetupStatus:
    return SetupStatus(setup_required=auth.setup_required(db))


@router.post("/setup", response_model=TokenResponse, status_code=status.HTTP_201_CREATED,
             summary="Create the first tenant workspace and administrator", responses={409: {"model": ProblemDetail}})
def setup(body: SetupRequest, request: Request, response: Response, db: Database) -> TokenResponse:
    ip, agent = _client(request)
    return _respond(auth.setup_workspace(db, body, client_ip=ip, user_agent=agent), request, response)


@router.post("/login", response_model=TokenResponse, summary="Authenticate; starts a refresh session",
             responses={401: {"model": ProblemDetail}, 429: {"model": ProblemDetail}})
def login(body: LoginRequest, request: Request, response: Response, db: Database) -> TokenResponse:
    ip, agent = _client(request)
    return _respond(auth.login(db, body.email, body.password, ip, agent), request, response)


@router.post("/refresh", response_model=TokenResponse,
             summary="Rotate the refresh token and issue a new access token",
             responses={401: {"model": ProblemDetail}, 403: {"model": ProblemDetail}, 409: {"model": ProblemDetail}})
def refresh(request: Request, response: Response, db: Database, body: RefreshRequest | None = None,
            requested_with: str | None = Header(default=None, alias=CSRF_HEADER)) -> TokenResponse:
    settings = get_settings()
    if _body_transport(request):
        token = body.refresh_token if body else None
    else:
        if not requested_with:
            raise Forbidden(f"The {CSRF_HEADER} header is required", code="csrf_header_missing")
        token = request.cookies.get(settings.auth_cookie_name)
    if not token:
        raise Unauthorized("Refresh token required", code="missing_refresh_token")
    ip, _agent = _client(request)
    try:
        return _respond(sessions.refresh(db, token, client_ip=ip), request, response)
    except Unauthorized:
        if not _body_transport(request):
            _clear_cookie(response)
        raise


def _claims(request: Request):
    header = request.headers.get("authorization", "")
    return decode_access_token(header.split(" ", 1)[1]) if " " in header else None


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT, summary="Sign out this session")
def logout(principal: CurrentPrincipal, request: Request, response: Response, db: Database) -> Response:
    claims = _claims(request)
    if claims is not None:
        sessions.logout(db, principal.user_id, claims.session_id)
    _clear_cookie(response)
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT,
             summary="Sign out every session of this user and revoke all their access tokens")
def logout_all(principal: CurrentPrincipal, response: Response, db: Database) -> Response:
    sessions.logout_all(db, principal.user_id)
    _clear_cookie(response)
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.post("/password", response_model=TokenResponse,
             summary="Change password; every other session is signed out", responses={401: {"model": ProblemDetail}})
def change_password(body: PasswordChangeRequest, principal: CurrentPrincipal, request: Request, response: Response,
                    db: Database) -> TokenResponse:
    ip, agent = _client(request)
    issued = sessions.change_password(db, principal.user_id, body.current_password, body.new_password,
                                      user_agent=agent, client_ip=ip)
    return _respond(issued, request, response)


@router.get("/sessions", response_model=list[SessionOut], summary="This user's active sessions")
def list_sessions(principal: CurrentPrincipal, request: Request, db: Database) -> list[SessionOut]:
    claims = _claims(request)
    current = claims.session_id if claims else None
    return [SessionOut.model_validate(s).model_copy(update={"current": s.id == current})
            for s in sessions.list_sessions(db, principal.user_id)]


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response,
               response_model=None, summary="Sign out one of your other sessions",
               responses={404: {"model": ProblemDetail}})
def revoke_session(session_id: str, principal: CurrentPrincipal, db: Database) -> Response:
    sessions.revoke_own_session(db, principal.user_id, session_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/me", response_model=CurrentUserOut, summary="The authenticated user and workspace")
def me(principal: CurrentPrincipal, db: Database) -> CurrentUserOut:
    tenant = db.get(Tenant, principal.tenant_id)
    return CurrentUserOut(id=principal.user_id, email=principal.email, role=principal.role,
                          tenant_id=principal.tenant_id, tenant_name=tenant.name if tenant else "Workspace")
