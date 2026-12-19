"""Decides whether an invoice has been paid, using only what the wallet received."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app import database as db
from app import zecd_client
from app.config import DEMO_MODE, ZEC_MIN_CONFIRMATIONS
from app.models import InvoiceData, InvoiceStatus


@dataclass(frozen=True)
class PaymentState:
    status: str  # waiting | underpaid | confirming | paid
    received: Decimal = Decimal("0")
    confirmations: int = 0
    required_confirmations: int = ZEC_MIN_CONFIRMATIONS


def evaluate(
    amount_due: Decimal, address: str, wallet_payments: list[zecd_client.Payment]
) -> tuple[PaymentState, str | None]:
    """Return the payment state, plus the txid once the invoice is fully paid and confirmed."""
    payments = [p for p in wallet_payments if p.address == address]
    received = sum((p.amount for p in payments), Decimal("0"))
    if not payments:
        return PaymentState("waiting"), None
    if received < amount_due:
        return PaymentState("underpaid", received), None

    confirmed = [p for p in payments if p.confirmations >= ZEC_MIN_CONFIRMATIONS]
    if sum((p.amount for p in confirmed), Decimal("0")) >= amount_due:
        largest = max(confirmed, key=lambda p: p.amount)
        return PaymentState("paid", received, min(p.confirmations for p in confirmed)), largest.txid
    return PaymentState("confirming", received, min(p.confirmations for p in payments)), None


async def refresh(invoice: InvoiceData) -> PaymentState:
    """Check the wallet and record the payment once it is confirmed. Raises WalletError."""
    if invoice.status == InvoiceStatus.PAID:
        return PaymentState("paid", invoice.payment_zec, ZEC_MIN_CONFIRMATIONS)
    if DEMO_MODE:
        return PaymentState("waiting")
    state, txid = evaluate(
        invoice.payment_zec, invoice.address, await zecd_client.received_payments()
    )
    if txid:
        await db.mark_paid(invoice.id, txid)
    return state


async def refresh_pending() -> None:
    """Record payments for every open invoice, even if the customer closed the checkout page."""
    if DEMO_MODE:
        return
    pending = await db.list_pending()
    if not pending:
        return
    wallet_payments = await zecd_client.received_payments()
    for invoice in pending:
        _, txid = evaluate(invoice.payment_zec, invoice.address, wallet_payments)
        if txid:
            await db.mark_paid(invoice.id, txid)
