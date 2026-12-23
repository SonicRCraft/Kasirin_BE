from datetime import date, datetime
from decimal import Decimal
from typing import Literal
import uuid

from pydantic import BaseModel, Field


class CategoryCreateRequest(BaseModel):
    category_name: str = Field(min_length=1, max_length=100)


class CategoryResponse(BaseModel):
    id: uuid.UUID
    category_name: str
    created_at: datetime


class ProductCreateRequest(BaseModel):
    category_id: uuid.UUID | None = None
    sku: str | None = Field(default=None, max_length=60)
    barcode: str | None = Field(default=None, max_length=80)
    product_name: str = Field(min_length=1, max_length=180)
    product_size: str | None = Field(default=None, max_length=60)
    unit: str = Field(default="pcs", min_length=1, max_length=30)
    cost_price: Decimal = Field(default=Decimal("0"), ge=0)
    selling_price: Decimal = Field(ge=0)
    current_stock: int = Field(default=0, ge=0)
    is_active: bool = True


class ProductUpdateRequest(BaseModel):
    category_id: uuid.UUID | None = None
    sku: str | None = Field(default=None, max_length=60)
    barcode: str | None = Field(default=None, max_length=80)
    product_name: str = Field(min_length=1, max_length=180)
    product_size: str | None = Field(default=None, max_length=60)
    unit: str = Field(default="pcs", min_length=1, max_length=30)
    cost_price: Decimal = Field(default=Decimal("0"), ge=0)
    selling_price: Decimal = Field(ge=0)
    current_stock: int = Field(default=0, ge=0)
    is_active: bool = True


class ProductStockAdjustRequest(BaseModel):
    delta: int = Field(description="Perubahan stok (+/-)")
    notes: str | None = None


class ProductResponse(BaseModel):
    id: uuid.UUID
    category_id: uuid.UUID | None
    category_name: str | None
    sku: str | None
    barcode: str | None
    product_name: str
    product_size: str | None
    unit: str
    cost_price: float
    selling_price: float
    current_stock: int
    img_object_key: str | None
    img_url: str | None
    is_active: bool
    created_at: datetime
    updated_at: datetime


class CheckoutItemInput(BaseModel):
    product_id: uuid.UUID
    qty: int = Field(ge=1)
    discount_amount: Decimal = Field(default=Decimal("0"), ge=0)


class CheckoutRequest(BaseModel):
    items: list[CheckoutItemInput] = Field(min_length=1)
    discount_amount: Decimal = Field(default=Decimal("0"), ge=0)
    tax_amount: Decimal = Field(default=Decimal("0"), ge=0)
    payment_method: Literal["cash", "qris", "transfer", "kasbon"] = "cash"
    amount_paid: Decimal = Field(ge=0)
    notes: str | None = None
    customer_name: str | None = Field(default=None, max_length=140)
    customer_phone: str | None = Field(default=None, max_length=30)
    due_date: date | None = None
    client_tx_id: str | None = Field(default=None, max_length=80)
    transacted_at: datetime | None = None


class VoidTransactionRequest(BaseModel):
    reason: str | None = Field(default="Dibatalkan oleh pemilik toko", max_length=300)


class TransactionItemResponse(BaseModel):
    id: uuid.UUID
    product_id: uuid.UUID
    product_name_snapshot: str
    unit_snapshot: str
    qty: int
    unit_price: float
    discount_amount: float
    line_total: float


class TransactionResponse(BaseModel):
    id: uuid.UUID
    invoice_number: str
    client_tx_id: str | None = None
    cashier_id: uuid.UUID
    cashier_name: str
    shift_id: uuid.UUID | None = None
    subtotal: float
    discount_amount: float
    tax_amount: float
    total_amount: float
    amount_paid: float
    change_amount: float
    payment_method: str
    status: str
    receipt_object_key: str | None
    receipt_proxy_url: str | None
    notes: str | None
    transacted_at: datetime
    voided_at: datetime | None
    items: list[TransactionItemResponse] = []


class OfflineSyncRequest(BaseModel):
    transactions: list[CheckoutRequest] = Field(min_length=1, max_length=50)


class OfflineSyncItemResult(BaseModel):
    client_tx_id: str | None = None
    status: Literal["synced", "already_synced", "failed"]
    error_code: str | None = None
    error_message: str | None = None
    transaction: TransactionResponse | None = None


class OfflineSyncResponse(BaseModel):
    synced_count: int
    already_synced_count: int
    failed_count: int
    results: list[OfflineSyncItemResult]


class ReceiptUrlResponse(BaseModel):
    invoice_number: str
    receipt_object_key: str
    presigned_url: str
    proxy_url: str
    whatsapp_share_text: str


class DailyTrendPoint(BaseModel):
    date: str
    revenue: float
    transactions: int


class TopProductPoint(BaseModel):
    product_id: uuid.UUID
    product_name: str
    unit: str
    qty_sold: int
    revenue: float


class PaymentMethodBreakdown(BaseModel):
    payment_method: str
    count: int
    total: float


class LowStockProduct(BaseModel):
    id: uuid.UUID
    product_name: str
    unit: str
    current_stock: int


class DashboardRopAlertPoint(BaseModel):
    alert_id: uuid.UUID
    product_id: uuid.UUID
    product_name: str
    unit: str
    current_stock: int
    rop_level: int
    recommended_eoq: int
    alert_type: str
    status: str


class DashboardSummaryResponse(BaseModel):
    today_revenue: float
    today_transactions: int
    today_items_sold: int
    today_avg_basket: float
    month_revenue: float
    month_transactions: int
    gross_profit_month: float | None = None
    inventory_asset_value: float | None = None
    open_rop_alerts_count: int = 0
    rop_alerts: list[DashboardRopAlertPoint] = []
    total_products: int
    daily_trend: list[DailyTrendPoint]
    top_products: list[TopProductPoint]
    payment_breakdown: list[PaymentMethodBreakdown]
    low_stock_products: list[LowStockProduct]
