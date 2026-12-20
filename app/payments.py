"""Decides whether an invoice has been paid, using only what the wallet received.

An invoice holds its exchange rate until it expires. A payment counts if the wallet saw it
before then, even if it confirms later. Anything seen after that is a late payment: it is kept
on the invoice for the merchant to see, but it never marks the invoice paid by itself.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal

from app import database as db
from app import zecd_client
from app.config import DEMO_MODE, ZEC_MIN_CONFIRMATIONS, ZECD_WALLET, ZECD_ZECPAY_WALLET
from app.models import InvoiceData, InvoiceStatus, ReceivedPayment

ZERO = Decimal("0")


@dataclass(frozen=True)
class PaymentState:
    status: str  # waiting | underpaid | confirming | paid | expired
    received: Decimal = ZERO  # counted towards the invoice
    confirmations: int = 0
    required_confirmations: int = ZEC_MIN_CONFIRMATIONS
    late: Decimal = ZERO  # seen after the invoice expired, not counted


@dataclass(frozen=True)
class Reconciliation:
    """What an invoice asked for against what its address received."""
    outcome: str  # waiting | confirming | paid | underpaid | overpaid | late | expired
    due: Decimal
    received: Decimal  # seen before the invoice expired
    late: Decimal  # seen after
    difference: Decimal  # received + late - due: negative if money is missing
    txids: list[str]
    closed: bool  # paid or expired, so the outcome changes only if more money arrives
    simulated: bool = False  # demo mode: no Zcash was sent
    payments: list[ReceivedPayment] = field(default_factory=list)

    @property
    def to_settle(self) -> Decimal:
        """Money the shop holds without a sale behind it."""
        if not self.closed:
            return ZERO
        if self.outcome in ("paid", "overpaid"):
            return max(ZERO, self.difference)
        return self.received + self.late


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


def reconcile(invoice: InvoiceData) -> Reconciliation:
    """Compare an invoice with the money recorded for it. Does not ask the wallet."""
    due, received, late = invoice.payment_zec, invoice.received_zec, invoice.late_zec
    paid = invoice.status == InvoiceStatus.PAID
    simulated = paid and invoice.txid is None
    if simulated:
        received = due
    expired = invoice.status == InvoiceStatus.EXPIRED or (
        received < due and now() > datetime.fromisoformat(invoice.expires_at)
    )
    if paid:
        outcome = "overpaid" if received + late > due else "paid"
    elif expired and late > 0:
        outcome = "late"
    elif received >= due:
        outcome = "confirming"
    elif received > 0:
        outcome = "underpaid"
    else:
        outcome = "expired" if expired else "waiting"
    return Reconciliation(
        outcome=outcome, due=due, received=received, late=late, difference=received + late - due,
        txids=list(dict.fromkeys(p.txid for p in invoice.payments)),
        closed=paid or expired, simulated=simulated, payments=invoice.payments,
    )


async def _apply(invoice: InvoiceData, mine: list[zecd_client.Payment]) -> PaymentState:
    """Record the payments the wallet has for this invoice, and what they mean for its status."""
    at = now()
    expires_at = datetime.fromisoformat(invoice.expires_at)
    if invoice.status != InvoiceStatus.PENDING:
        # A wallet that is still syncing must not erase money it already confirmed.
        known = {p.txid for p in mine}
        mine = mine + [
            zecd_client.Payment(invoice.address, p.txid, p.amount, p.confirmations)
            for p in invoice.payments if p.txid not in known and p.confirmations >= ZEC_MIN_CONFIRMATIONS
        ]
    seen = await db.record_sightings(invoice.address, {p.txid: first_seen(p, at) for p in mine})
    state, txid = evaluate(invoice.payment_zec, invoice.address, mine, expires_at, seen, at)

    recorded = [
        ReceivedPayment(txid=p.txid, amount=p.amount, late=seen[p.txid] > expires_at,
                        confirmations=min(p.confirmations, ZEC_MIN_CONFIRMATIONS))
        for p in mine
    ]
    if recorded != invoice.payments:
        await db.save_payments(invoice.id, recorded)
    if invoice.status == InvoiceStatus.PAID:
        return state
    if txid:
        await db.mark_paid(invoice.id, txid)
    elif state.status == "expired":
        await db.set_unpaid_status(invoice.id, InvoiceStatus.EXPIRED)
    elif invoice.status == InvoiceStatus.EXPIRED:
        # The wallet caught up and found a payment made in time.
        await db.set_unpaid_status(invoice.id, InvoiceStatus.PENDING)
    return state


def _settled(invoice: InvoiceData, mine: list[zecd_client.Payment]) -> bool:
    """Nothing new to record: the invoice is closed and every payment is already confirmed."""
    confirmed = {(p.txid, p.amount) for p in invoice.payments if p.confirmations >= ZEC_MIN_CONFIRMATIONS}
    return (
        invoice.status != InvoiceStatus.PENDING
        and all((p.txid, p.amount) in confirmed for p in invoice.payments)
        and all((p.txid, p.amount) in confirmed for p in mine)
    )


def wallet_for(invoice: InvoiceData) -> str:
    """Sales are paid to the merchant; AI invoice packs to ZecPay's own wallet."""
    return ZECD_ZECPAY_WALLET if invoice.kind == "ai_pack" else ZECD_WALLET


async def refresh(invoice: InvoiceData) -> PaymentState:
    """Check the wallet and record the payment once it is confirmed. Raises WalletError."""
    if invoice.status == InvoiceStatus.PAID:
        return PaymentState("paid", reconcile(invoice).received, ZEC_MIN_CONFIRMATIONS, late=invoice.late_zec)
    received = [] if DEMO_MODE else await zecd_client.received_payments(wallet_for(invoice))
    return await _apply(invoice, [p for p in received if p.address == invoice.address])


async def refresh_all() -> None:
    """Check every invoice, even if the customer closed the checkout page. Paid ones too: a
    second payment to the same address is an overpayment the shop must see."""
    by_wallet: dict[str, dict[str, list[zecd_client.Payment]]] = {}
    for invoice in await db.all_invoices():
        wallet = wallet_for(invoice)
        if wallet not in by_wallet:
            by_wallet[wallet] = {}
            for payment in [] if DEMO_MODE else await zecd_client.received_payments(wallet):
                by_wallet[wallet].setdefault(payment.address, []).append(payment)
        mine = by_wallet[wallet].get(invoice.address, [])
        if not _settled(invoice, mine):
            await _apply(invoice, mine)
