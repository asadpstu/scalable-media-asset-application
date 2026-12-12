"""Authentication and initial setup schemas."""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from .common import normalize_email


class SetupStatus(BaseModel):
    setup_required: bool
    application_name: str = "Scalable Media Asset Server"


class SetupRequest(BaseModel):
    tenant_name: str = Field(min_length=2, max_length=200, examples=["Robotics Platform Team"])
    admin_email: str = Field(min_length=5, max_length=320, examples=["admin@example.com"])
    password: str = Field(min_length=12, max_length=72, description="Initial administrator password (12-72 chars)")

    @field_validator("admin_email")
    @classmethod
    def check_admin_email(cls, value):
        return normalize_email(value)


class LoginRequest(BaseModel):
    email: str = Field(max_length=320, examples=["admin@example.com"])
    password: str = Field(max_length=72)


class TokenResponse(BaseModel):
    access_token: str = Field(description="Signed JWT bearer token (short-lived)")
    token_type: Literal["bearer"] = "bearer"
    expires_in_seconds: int
    session_id: str | None = Field(default=None, description="The refresh session this token belongs to")
    refresh_token: str | None = Field(
        default=None, description="Only for API clients that send `X-Token-Transport: body`; browsers receive it "
        "as an HttpOnly cookie instead")
    refresh_expires_in_seconds: int | None = None


class RefreshRequest(BaseModel):
    refresh_token: str | None = Field(default=None, max_length=200,
                                      description="Body transport only; browsers send the HttpOnly cookie")


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(max_length=72)
    new_password: str = Field(min_length=12, max_length=72)


class SessionOut(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    created_at: datetime
    last_used_at: datetime
    expires_at: datetime
    user_agent: str | None = None
    client_ip: str | None = None
    current: bool = False


class UserAdminOut(BaseModel):
    model_config = {"from_attributes": True}

    id: str
    email: str
    role: str
    is_active: bool
    tenant_id: str


class UserActiveUpdate(BaseModel):
    is_active: bool


class CurrentUserOut(BaseModel):
    id: str
    email: str
    role: str
    tenant_id: str
    tenant_name: str
