import uuid
from datetime import datetime

from pydantic import BaseModel, EmailStr, Field


class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=10)


class TokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int
    user_id: uuid.UUID
    email: str
    role: str


class UserMeResponse(BaseModel):
    id: uuid.UUID
    email: str
    role: str
    external_user_id: str | None = None
    scopes: list[str] = Field(default_factory=list)
    is_active: bool
    auth_type: str
    created_at: datetime


class SessionSummaryResponse(BaseModel):
    id: uuid.UUID
    ip_address: str | None = None
    user_agent: str | None = None
    expires_at: datetime
    revoked_at: datetime | None = None
    created_at: datetime


class CreateApiKeyRequest(BaseModel):
    name: str = Field(min_length=2, max_length=128)
    scopes: list[str] = Field(default_factory=lambda: ["chat:invoke", "models:read"])
    rate_limit_rpm: int = Field(default=120, ge=1, le=6000)
    expires_in_days: int | None = Field(default=None, ge=1, le=3650)


class ApiKeyCreatedResponse(BaseModel):
    id: uuid.UUID
    name: str
    key_prefix: str
    api_key: str
    scopes: list[str]
    rate_limit_rpm: int
    expires_at: datetime | None
    created_at: datetime


class ApiKeySummaryResponse(BaseModel):
    id: uuid.UUID
    name: str
    key_prefix: str
    scopes: list[str]
    rate_limit_rpm: int
    expires_at: datetime | None
    revoked_at: datetime | None
    last_used_at: datetime | None
    created_at: datetime
