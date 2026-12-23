from datetime import datetime
from typing import Literal
import uuid

from pydantic import BaseModel, EmailStr, Field


class TenantProfileUpdate(BaseModel):
    tenant_name: str = Field(min_length=2, max_length=150)
    business_type: Literal["kelontong", "sembako", "minimarket", "lainnya"] = "kelontong"
    phone: str | None = Field(default=None, max_length=30)
    address: str | None = None
    receipt_footer: str | None = None


class RoleResponse(BaseModel):
    id: uuid.UUID
    code: str
    role_name: str
    description: str | None
    is_system: bool


class UserCreateRequest(BaseModel):
    username: str = Field(min_length=3, max_length=80)
    email: EmailStr
    full_name: str = Field(min_length=2, max_length=150)
    password: str = Field(min_length=6, max_length=128)
    role_code: Literal["owner", "kasir", "admin_gudang"] = "kasir"
    phone: str | None = Field(default=None, max_length=30)
    address: str | None = None


class UserUpdateRequest(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=150)
    phone: str | None = Field(default=None, max_length=30)
    address: str | None = None
    role_code: Literal["owner", "kasir", "admin_gudang"] | None = None
    is_active: bool | None = None
    password: str | None = Field(default=None, min_length=6, max_length=128)


class UserItemResponse(BaseModel):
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
    created_at: datetime


class SeatQuotaResponse(BaseModel):
    plan_code: str
    plan_name: str
    base_max_users: int
    addon_users: int
    effective_max_users: int
    active_users: int
    remaining_slots: int


class UserListResponse(BaseModel):
    items: list[UserItemResponse]
    quota: SeatQuotaResponse


class AddonPurchaseRequest(BaseModel):
    quantity: int = Field(ge=1, le=50, description="Jumlah tambahan slot user (misal 1 atau 5)")
    payment_method: Literal["bank_transfer", "qris", "va"] = "bank_transfer"
    auto_activate: bool = True


class UpgradePlanRequest(BaseModel):
    target_plan_code: Literal["biasa", "premium"]
    payment_method: Literal["bank_transfer", "qris", "va"] = "bank_transfer"
    auto_activate: bool = True
    desired_subdomain: str | None = Field(default=None, max_length=60)
    extra_users: int = Field(default=0, ge=0, le=50)


class AddonItemResponse(BaseModel):
    id: uuid.UUID
    addon_type: str
    quantity: int
    unit_price: float
    status: str
    starts_at: datetime
    expires_at: datetime


class InvoiceItemResponse(BaseModel):
    id: uuid.UUID
    invoice_number: str
    invoice_type: str
    amount: float
    status: str
    payment_method: str | None
    proof_object_key: str | None
    proof_url: str | None
    paid_at: datetime | None
    created_at: datetime


class SubscriptionCurrentResponse(BaseModel):
    plan_code: str
    plan_name: str
    monthly_price: float
    status: str
    starts_at: datetime
    ends_at: datetime
    features: dict
    quota: SeatQuotaResponse
    addons: list[AddonItemResponse]
    invoices: list[InvoiceItemResponse]
