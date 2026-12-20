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


class ReceivedPayment(BaseModel):
    """One payment to an invoice's address."""
    txid: str
    amount: Decimal
    confirmations: int  # counted only up to the number the shop requires
    late: bool = False  # first seen after the invoice expired


class Refund(BaseModel):
    """Money the shop returns from its own wallet. `amount_zec` becomes what was really sent."""
    id: str
    invoice_id: str
    address: str
    amount_zec: Decimal
    status: str = "prepared"  # prepared | sent | confirmed | cancelled
    created_at: str
    txids: list[str] = []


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
    payment_zec: Decimal  # what the customer pays; equals total_zec
    payment_uri: str
    qr_code: str
    memo: str
    address: str
    status: InvoiceStatus = InvoiceStatus.PENDING
    created_at: str = ""
    expires_at: str = ""  # the exchange rate is held until then
    paid_at: Optional[str] = None
    received_zec: Decimal = Decimal("0")  # seen before the invoice expired
    late_zec: Decimal = Decimal("0")  # seen after it expired, never counted as payment
    payments: list[ReceivedPayment] = []  # every payment behind those two amounts
    refund_address: Optional[str] = None  # given by the customer before paying
    txid: Optional[str] = None  # None on a paid invoice means the payment was simulated
    ai_cost_cents: float = 0.0
    kind: str = "sale"  # sale: paid to the merchant | ai_pack: paid to ZecPay for AI invoices
    ai_used: bool = False  # parsed by AI, so it used one AI invoice
    pack_invoices: int = 0  # AI invoices an ai_pack adds once paid
    receipt_text: Optional[str] = None  # saved, so the receipt is written by AI only once


class ReceiptData(BaseModel):
    invoice: InvoiceData
    receipt_text: str
