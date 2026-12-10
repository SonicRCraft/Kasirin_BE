from datetime import date, datetime
from decimal import Decimal
from typing import Literal
import uuid

from pydantic import BaseModel, Field


class SupplierCreateRequest(BaseModel):
    supplier_name: str = Field(min_length=2, max_length=150)
    contact_person: str | None = Field(default=None, max_length=120)
    phone: str | None = Field(default=None, max_length=30)
    address: str | None = None
    default_lead_time_days: int = Field(default=2, ge=0, le=90)


class SupplierResponse(BaseModel):
    id: uuid.UUID
    supplier_name: str
    contact_person: str | None
    phone: str | None
    address: str | None
    default_lead_time_days: int
    is_active: bool
    created_at: datetime


class InventoryConfigUpdateRequest(BaseModel):
    preferred_supplier_id: uuid.UUID | None = None
    calc_mode: Literal["auto", "manual"] = "auto"
    ordering_cost: Decimal = Field(default=Decimal("15000"), ge=0)
    holding_cost_rate: Decimal = Field(default=Decimal("0.2000"), ge=0, le=5)
    manual_annual_demand: Decimal | None = Field(default=None, ge=0)
    manual_holding_cost: Decimal | None = Field(default=None, ge=0)
    lead_time_days: int = Field(default=2, ge=0, le=90)
    safety_stock: int = Field(default=2, ge=0)


class EoqRopProductRow(BaseModel):
    product_id: uuid.UUID
    product_name: str
    sku: str | None
    unit: str
    cost_price: float
    current_stock: int
    preferred_supplier_id: uuid.UUID | None
    preferred_supplier_name: str | None
    calc_mode: str
    ordering_cost: float
    holding_cost_rate: float
    manual_annual_demand: float | None
    manual_holding_cost: float | None
    lead_time_days: int
    safety_stock: int
    avg_daily_demand: int
    eoq_qty: int
    rop_level: int
    needs_reorder: bool
    last_calculated_at: datetime | None


class StockMovementResponse(BaseModel):
    id: uuid.UUID
    product_id: uuid.UUID
    product_name: str
    unit: str
    created_by_name: str | None
    movement_type: str
    qty_delta: int
    stock_before: int
    stock_after: int
    reference_type: str | None
    reference_id: uuid.UUID | None
    notes: str | None
    created_at: datetime


class StockOpnameRequest(BaseModel):
    product_id: uuid.UUID
    actual_stock: int = Field(ge=0)
    notes: str | None = Field(default=None, max_length=300)


class StockAlertResponse(BaseModel):
    id: uuid.UUID
    product_id: uuid.UUID
    product_name: str
    unit: str
    cost_price: float
    current_stock: int
    preferred_supplier_id: uuid.UUID | None
    preferred_supplier_name: str | None
    alert_type: str
    stock_at_trigger: int
    rop_at_trigger: int
    recommended_eoq: int
    status: str
    linked_po_id: uuid.UUID | None
    triggered_at: datetime
    resolved_at: datetime | None


class PurchaseOrderItemInput(BaseModel):
    product_id: uuid.UUID
    ordered_qty: int = Field(ge=1)
    unit_cost: Decimal | None = Field(default=None, ge=0)


class PurchaseOrderCreateRequest(BaseModel):
    supplier_id: uuid.UUID
    expected_date: date | None = None
    notes: str | None = None
    submit_immediately: bool = False
    items: list[PurchaseOrderItemInput] = Field(min_length=1)


class CreatePoFromAlertRequest(BaseModel):
    supplier_id: uuid.UUID | None = None
    ordered_qty: int | None = Field(default=None, ge=1)
    submit_immediately: bool = False


class PurchaseOrderReceiveItemInput(BaseModel):
    item_id: uuid.UUID
    received_qty: int = Field(ge=0)
    unit_cost: Decimal | None = Field(default=None, ge=0)


class PurchaseOrderReceiveRequest(BaseModel):
    items: list[PurchaseOrderReceiveItemInput] = []


class PurchaseOrderItemResponse(BaseModel):
    id: uuid.UUID
    product_id: uuid.UUID
    product_name: str
    unit: str
    ordered_qty: int
    received_qty: int
    unit_cost: float
    line_total: float


class PurchaseOrderResponse(BaseModel):
    id: uuid.UUID
    po_number: str
    supplier_id: uuid.UUID
    supplier_name: str
    created_by_name: str
    status: str
    total_cost: float
    expected_date: date | None
    ordered_at: datetime | None
    received_at: datetime | None
    notes: str | None
    created_at: datetime
    items: list[PurchaseOrderItemResponse]
