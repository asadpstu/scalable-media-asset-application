"""Authentication and initial setup schemas."""
from __future__ import annotations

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
    access_token: str = Field(description="Signed JWT bearer token")
    token_type: Literal["bearer"] = "bearer"
    expires_in_seconds: int


class CurrentUserOut(BaseModel):
    id: str
    email: str
    role: str
    tenant_id: str
    tenant_name: str
