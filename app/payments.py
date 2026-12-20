"""Decides whether an invoice has been paid, using only what the wallet received.

An invoice holds its exchange rate until it expires. A payment counts if the wallet saw it
before then, even if it confirms later. Anything seen after that is a late payment: it is kept
on the invoice for the merchant to see, but it never marks the invoice paid by itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from app import database as db
from app import zecd_client
from app.config import DEMO_MODE, ZEC_MIN_CONFIRMATIONS, ZECD_WALLET, ZECD_ZECPAY_WALLET
from app.models import InvoiceData, InvoiceStatus

ZERO = Decimal("0")


@dataclass(frozen=True)
class PaymentState:
    status: str  # waiting | underpaid | confirming | paid | expired
    received: Decimal = ZERO  # counted towards the invoice
    confirmations: int = 0
    required_confirmations: int = ZEC_MIN_CONFIRMATIONS
    late: Decimal = ZERO  # seen after the invoice expired, not counted


def now() -> datetime:
    return datetime.now(timezone.utc)


def evaluate(
    amount_due: Decimal,
    address: str,
    wallet_payments: list[zecd_client.Payment],
    expires_at: datetime | None = None,
    seen: dict[str, datetime] | None = None,
    at: datetime | None = None,
) -> tuple[PaymentState, str | None]:
    """Return the payment state, plus the txid once the invoice is fully paid and confirmed.

    `seen` maps txid to when the payment was first seen; a payment missing from it counts as
    seen at `at`. Without `expires_at` the invoice never expires.
    """
    at = at or now()
    seen = seen or {}
    payments = [p for p in wallet_payments if p.address == address]
    counted = [p for p in payments if expires_at is None or seen.get(p.txid, at) <= expires_at]
    late = sum((p.amount for p in payments if p not in counted), ZERO)
    received = sum((p.amount for p in counted), ZERO)

    if received >= amount_due:
        confirmed = [p for p in counted if p.confirmations >= ZEC_MIN_CONFIRMATIONS]
        if sum((p.amount for p in confirmed), ZERO) >= amount_due:
            largest = max(confirmed, key=lambda p: p.amount)
            return PaymentState("paid", received, min(p.confirmations for p in confirmed), late=late), largest.txid
        return PaymentState("confirming", received, min(p.confirmations for p in counted), late=late), None
    if expires_at is not None and at > expires_at:
        return PaymentState("expired", received, late=late), None
    if not counted:
        return PaymentState("waiting"), None
    return PaymentState("underpaid", received), None


def first_seen(payment: zecd_client.Payment, at: datetime) -> datetime:
    """The earliest time we know the wallet had this payment."""
    if payment.time > 0:
        return min(at, datetime.fromtimestamp(payment.time, timezone.utc))
    return at


async def _apply(invoice: InvoiceData, wallet_payments: list[zecd_client.Payment]) -> PaymentState:
    at = now()
    mine = [p for p in wallet_payments if p.address == invoice.address]
    seen = await db.record_sightings(invoice.address, {p.txid: first_seen(p, at) for p in mine})
    state, txid = evaluate(
        invoice.payment_zec, invoice.address, mine,
        datetime.fromisoformat(invoice.expires_at), seen, at,
    )
    if txid:
        await db.mark_paid(invoice.id, txid)
    elif state.status == "expired":
        await db.set_unpaid_status(invoice.id, InvoiceStatus.EXPIRED, state.received + state.late)
    elif invoice.status == InvoiceStatus.EXPIRED:
        # The wallet caught up and found a payment made in time.
        await db.set_unpaid_status(invoice.id, InvoiceStatus.PENDING, ZERO)
    return state


def wallet_for(invoice: InvoiceData) -> str:
    """Sales are paid to the merchant; AI invoice packs to ZecPay's own wallet."""
    return ZECD_ZECPAY_WALLET if invoice.kind == "ai_pack" else ZECD_WALLET


async def refresh(invoice: InvoiceData) -> PaymentState:
    """Check the wallet and record the payment once it is confirmed. Raises WalletError."""
    if invoice.status == InvoiceStatus.PAID:
        return PaymentState("paid", invoice.payment_zec, ZEC_MIN_CONFIRMATIONS)
    if DEMO_MODE:
        return await _apply(invoice, [])
    return await _apply(invoice, await zecd_client.received_payments(wallet_for(invoice)))


async def refresh_unpaid() -> None:
    """Check every unpaid invoice, even if the customer closed the checkout page."""
    by_wallet: dict[str, list[zecd_client.Payment]] = {}
    for invoice in await db.list_unpaid():
        wallet = wallet_for(invoice)
        if wallet not in by_wallet:
            by_wallet[wallet] = [] if DEMO_MODE else await zecd_client.received_payments(wallet)
        await _apply(invoice, by_wallet[wallet])
