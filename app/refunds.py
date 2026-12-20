"""Refunds: the site works out what may be returned, the shop pays it from its own wallet.

The site's wallet is watch-only, so it cannot send money. It prepares a ZIP-321 payment link with
a memo that names the refund, and then recognises that payment among the shop's outgoing ones.
"""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

from app import database as db
from app import payments, zecd_client
from app.config import DEMO_MODE, ZEC_MIN_CONFIRMATIONS, ZECD_WALLET
from app.models import InvoiceData, InvoiceStatus, Refund
from app.payments import ZERO
from app.zcash_utils import build_zip321_uri, generate_qr_base64


class RefundError(ValueError):
    """The refund is not allowed. The message is shown to the user."""


def confirmed_money(invoice: InvoiceData) -> Decimal:
    """What really arrived. Simulated and unconfirmed payments cannot be refunded."""
    return sum((p.amount for p in invoice.payments if p.confirmations >= ZEC_MIN_CONFIRMATIONS), ZERO)


def total(refunds: list[Refund], *statuses: str) -> Decimal:
    return sum((r.amount_zec for r in refunds if r.status in statuses), ZERO)


def available(invoice: InvoiceData, refunds: list[Refund]) -> Decimal:
    """What can still be returned: confirmed money minus every refund already made or prepared."""
    if invoice.kind != "sale" or not payments.reconcile(invoice).closed:
        return ZERO
    return max(ZERO, confirmed_money(invoice) - total(refunds, "prepared", "sent", "confirmed"))


def suggested(invoice: InvoiceData, refunds: list[Refund]) -> Decimal:
    """The money without a sale behind it; the whole payment if the sale itself is returned."""
    left = available(invoice, refunds)
    extra = payments.reconcile(invoice).to_settle - total(refunds, "prepared", "sent", "confirmed")
    return min(left, extra) if extra > 0 else left


async def set_address(invoice: InvoiceData, address: str) -> None:
    """The customer sets it before paying. Afterwards it is fixed, so nobody can redirect the
    refund; if the customer gave none, the shop can still add one once the invoice is closed."""
    if invoice.kind != "sale":
        raise RefundError("AI invoice packs are not refunded through the shop.")
    if invoice.status == InvoiceStatus.PENDING:
        await payments.refresh(invoice)
        invoice = await db.get_invoice(invoice.id)
    if invoice.payments and (invoice.refund_address or not payments.reconcile(invoice).closed):
        raise RefundError("The refund address can no longer be changed: a payment has already arrived.")
    address = address.strip()
    if len(address) > 600 or not await zecd_client.is_shielded_address(address):
        raise RefundError("This is not a shielded Zcash testnet address. It should start with utest1.")
    if await zecd_client.is_own_address(address):
        raise RefundError("This address belongs to the shop. Enter an address from the customer's wallet.")
    if not await db.set_refund_address(invoice.id, address, len(invoice.payments)):
        raise RefundError("A payment has just arrived, so the refund address was not changed.")


def _amount(text: str) -> Decimal:
    try:
        amount = Decimal(text.strip())
    except InvalidOperation:
        amount = ZERO
    if not amount.is_finite() or amount <= 0 or amount >= 21_000_000 or amount != round(amount, 8):
        raise RefundError("Enter the refund in ZEC as a positive number with at most 8 decimals.")
    return amount


async def prepare(invoice: InvoiceData, amount_text: str) -> Refund:
    amount = _amount(amount_text)
    if invoice.kind != "sale" or not payments.reconcile(invoice).closed:
        raise RefundError("This invoice can still be paid, so there is nothing to refund yet.")
    if not invoice.refund_address:
        raise RefundError("Add the customer's refund address first.")
    refund = Refund(
        id=secrets.token_hex(4).upper(), invoice_id=invoice.id, address=invoice.refund_address,
        amount_zec=amount, created_at=payments.now().isoformat(),
    )
    if not await db.add_refund(refund, limit=confirmed_money(invoice)):
        left = available(invoice, await db.list_refunds(invoice.id))
        raise RefundError(f"At most {left:.8f} ZEC can still be refunded for this invoice.")
    return refund


async def cancel(invoice_id: str, refund_id: str) -> None:
    await refresh()  # it may have been paid a moment ago
    if not await db.cancel_refund(invoice_id, refund_id):
        raise RefundError("This refund was already paid, so it cannot be cancelled.")


def memo(refund: Refund) -> str:
    return f"Refund {refund.id} for invoice #{refund.invoice_id}"


def payment_request(refund: Refund) -> dict[str, str]:
    uri = build_zip321_uri(refund.address, refund.amount_zec, memo=memo(refund), label="Refund")
    return {"uri": uri, "qr_code": generate_qr_base64(uri)}


def match(refunds: list[Refund], sent: list[zecd_client.SentPayment]) -> dict[str, list[zecd_client.SentPayment]]:
    """Find the outgoing payments of each refund.

    The memo is unique, and it also finds a refund paid twice or after it was cancelled. A wallet
    that dropped the memo is matched by the exact address and amount, once per refund.
    """
    found = {r.id: [p for p in sent if p.memo.strip() == memo(r)] for r in refunds}
    taken = {p.txid for matches in found.values() for p in matches}
    # A refund that already owns a transaction keeps it, so a new one cannot claim it.
    taken |= {txid for r in refunds for txid in r.txids}
    for refund in refunds:
        if found[refund.id] or refund.status == "cancelled":
            continue
        earliest = (datetime.fromisoformat(refund.created_at) - timedelta(minutes=1)).timestamp()
        for p in sent:
            if p.memo or p.address != refund.address or p.amount != refund.amount_zec:
                continue
            if p.txid in refund.txids or (p.txid not in taken and p.time >= earliest):
                found[refund.id] = [p]
                taken.add(p.txid)
                break
    return found


async def refresh() -> None:
    """Record which prepared refunds the shop's wallet has paid. Raises WalletError."""
    refunds = await db.list_refunds()
    if DEMO_MODE or not refunds:
        return
    found = match(refunds, await zecd_client.sent_payments(ZECD_WALLET))
    for refund in refunds:
        live = [p for p in found[refund.id] if p.confirmations >= 0]
        if live:
            # What was really sent, even if that is not what was prepared.
            updated = refund.model_copy(update={
                "amount_zec": sum((p.amount for p in live), ZERO),
                "status": "confirmed" if min(p.confirmations for p in live) >= ZEC_MIN_CONFIRMATIONS else "sent",
                "txids": list(dict.fromkeys(p.txid for p in live)),
            })
        elif found[refund.id] and refund.status == "sent":
            # The wallet says the transaction expired and can never confirm: it can be paid again.
            updated = refund.model_copy(update={"status": "prepared", "txids": []})
        else:
            # Missing is not proof of anything: the wallet may still be syncing.
            continue
        if updated != refund:
            await db.update_refund(updated)
