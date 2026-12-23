from datetime import datetime
from typing import Literal
import uuid

from pydantic import BaseModel, EmailStr, Field


class RegisterRequest(BaseModel):
    tenant_name: str = Field(min_length=2, max_length=150)
    business_type: Literal["kelontong", "sembako", "minimarket", "lainnya"] = "kelontong"
    phone: str | None = Field(default=None, max_length=30)
    address: str | None = None
    full_name: str = Field(min_length=2, max_length=150)
    username: str = Field(min_length=3, max_length=80)
    email: EmailStr
    password: str = Field(min_length=6, max_length=128)
    plan_code: Literal["biasa", "premium"] = "biasa"
    registration_mode: Literal["trial", "paid"] = "trial"
    subdomain: str | None = Field(default=None, max_length=60)
    extra_users: int = Field(default=0, ge=0, le=50)


class LoginRequest(BaseModel):
    identifier: str = Field(min_length=2, description="Email atau username")
    password: str = Field(min_length=1)
    tenant_slug: str | None = None


class RefreshRequest(BaseModel):
    refresh_token: str = Field(min_length=10)


class LogoutRequest(BaseModel):
    refresh_token: str | None = None


class TokenPairResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int


class UserSummary(BaseModel):
    id: uuid.UUID
    username: str
    email: str
    full_name: str
    phone: str | None
    address: str | None
    is_active: bool
    role_code: str
    role_name: str
    last_login_at: datetime | None


class TenantSummary(BaseModel):
    id: uuid.UUID
    tenant_name: str
    slug: str
    business_type: str
    phone: str | None
    address: str | None
    logo_object_key: str | None
    logo_url: str | None
    receipt_footer: str | None


class PlanSummary(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    monthly_price: float
    max_users: int
    features: dict


class MeResponse(BaseModel):
    user: UserSummary
    tenant: TenantSummary
    permissions: list[str]
    plan: PlanSummary
    subscription_status: str
    subscription_ends_at: datetime
    pending_invoice_id: uuid.UUID | None = None
    pending_invoice_number: str | None = None
    pending_amount: float | None = None


class AuthResponse(BaseModel):
    tokens: TokenPairResponse
    me: MeResponse
