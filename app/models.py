"""Pydantic models for API requests and invoice data."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


class InvoiceStatus(str, Enum):
    PENDING = "pending"
    PAID = "paid"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


class LineItem(BaseModel):
    description: str
    quantity: int = 1
    unit_price_kzt: Decimal


class CreateInvoiceRequest(BaseModel):
    merchant_name: str = "My Store"
    description: str = Field(..., min_length=3, max_length=2000)
    customer_name: Optional[str] = None


class InvoiceData(BaseModel):
    id: str
    merchant_name: str
    customer_name: Optional[str] = None
    items: list[LineItem]
    total_kzt: Decimal
    total_zec: Decimal
    zec_kzt_rate: Decimal
    service_fee_zec: Decimal
    payment_zec: Decimal  # total_zec + service_fee_zec
    payment_uri: str
    qr_code: str
    memo: str
    address: str
    status: InvoiceStatus = InvoiceStatus.PENDING
    created_at: str = ""
    expires_at: str = ""  # the exchange rate is held until then
    paid_at: Optional[str] = None
    late_zec: Decimal = Decimal("0")  # arrived for an expired invoice and was not counted
    txid: Optional[str] = None  # None on a paid invoice means the payment was simulated
    ai_cost_cents: float = 0.0


class InvoiceListItem(BaseModel):
    id: str
    merchant_name: str
    total_kzt: Decimal
    payment_zec: Decimal
    status: InvoiceStatus
    created_at: str
    late_zec: Decimal = Decimal("0")


class ReceiptData(BaseModel):
    invoice: InvoiceData
    receipt_text: str
