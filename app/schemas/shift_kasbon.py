from datetime import date, datetime
from decimal import Decimal
from typing import Literal
import uuid

from pydantic import BaseModel, Field


class ShiftOpenRequest(BaseModel):
    opening_cash: Decimal = Field(default=Decimal("0"), ge=0)
    notes: str | None = Field(default=None, max_length=500)


class ShiftCloseRequest(BaseModel):
    closing_cash_actual: Decimal = Field(ge=0)
    notes: str | None = Field(default=None, max_length=500)


class ShiftResponse(BaseModel):
    id: uuid.UUID
    cashier_id: uuid.UUID
    cashier_name: str
    status: str
    opening_cash: float
    expected_cash: float | None = None
    closing_cash_actual: float | None = None
    cash_difference: float | None = None
    total_cash_sales: float
    total_non_cash_sales: float
    total_kasbon_sales: float
    total_kasbon_cash_collected: float
    transaction_count: int
    notes: str | None = None
    opened_at: datetime
    closed_at: datetime | None = None


class KasbonCreateRequest(BaseModel):
    customer_name: str = Field(min_length=1, max_length=140)
    customer_phone: str | None = Field(default=None, max_length=30)
    total_amount: Decimal = Field(gt=0)
    paid_amount: Decimal = Field(default=Decimal("0"), ge=0)
    due_date: date | None = None
    notes: str | None = Field(default=None, max_length=500)


class KasbonPaymentCreateRequest(BaseModel):
    amount: Decimal = Field(gt=0)
    payment_method: Literal["cash", "qris", "transfer"] = "cash"
    notes: str | None = Field(default=None, max_length=500)


class KasbonPaymentResponse(BaseModel):
    id: uuid.UUID
    amount: float
    payment_method: str
    received_by: uuid.UUID
    received_by_name: str
    notes: str | None = None
    paid_at: datetime


class KasbonRecordResponse(BaseModel):
    id: uuid.UUID
    transaction_id: uuid.UUID | None = None
    invoice_number: str | None = None
    customer_name: str
    customer_phone: str | None = None
    total_amount: float
    paid_amount: float
    remaining_amount: float
    status: str
    due_date: date | None = None
    notes: str | None = None
    created_by: uuid.UUID
    created_by_name: str
    created_at: datetime
    updated_at: datetime
    payments: list[KasbonPaymentResponse] = []


class KasbonSummaryResponse(BaseModel):
    total_unpaid_amount: float
    active_kasbon_count: int
    total_paid_amount: float
    items: list[KasbonRecordResponse]


class KasbonWhatsappReminderResponse(BaseModel):
    whatsapp_url: str
    message_text: str
    phone_normalized: str | None = None
