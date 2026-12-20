"""AI-powered invoice parsing via Overpay inference API."""

from __future__ import annotations

import json
import re
from decimal import Decimal

from app.models import LineItem
from app.overpay_client import infer, OverpayError

INVOICE_PARSE_PROMPT = """You are a merchant invoice assistant. Parse the following natural language description of a sale into structured line items.

Input: "{description}"

Return ONLY valid JSON with this exact structure, no other text:
{{
  "items": [
    {{"description": "Item name", "quantity": 1, "unit_price_kzt": 1200}}
  ],
  "currency": "KZT",
  "notes": "Any relevant notes"
}}

Rules:
- Extract each item with its quantity and price in KZT
- If no currency specified, assume KZT
- If a total is given without items, create one item with that total
- Quantities must be positive integers
- Prices must be positive numbers
- Never invent a price. If any item has no price, return an empty items list
- Keep descriptions concise but clear"""

RECEIPT_PROMPT = """Generate a brief, professional payment receipt for this invoice.

Invoice #{invoice_id}
Merchant: {merchant_name}
Items:
{items_text}
Total: {total_kzt} KZT = {total_zec} ZEC
Payment: {payment_zec} ZEC

Write a short, friendly receipt confirmation (3-4 sentences) mentioning the merchant, total paid, and that it was a private Zcash payment. Do not use markdown. Keep it under 100 words."""


class InvoiceParseError(Exception):
    """The AI gave no usable items. The caller must ask the merchant, never guess a price."""


class AiUnavailable(InvoiceParseError):
    """Overpay did not answer, so the merchant's text is not to blame."""


async def parse_invoice_description(description: str) -> tuple[list[LineItem], float]:
    """Parse a natural language description into structured line items.

    Returns (items, ai_cost_cents). Raises InvoiceParseError if the AI is unavailable or any
    item lacks a valid quantity or price.
    """
    try:
        result = await infer(INVOICE_PARSE_PROMPT.format(description=description))
    except OverpayError as error:
        raise AiUnavailable(str(error)) from error

    json_match = re.search(r"\{[\s\S]*\}", result.get("description") or "")
    if not json_match:
        raise InvoiceParseError("The AI answer has no JSON")
    try:
        items = [_line_item(raw) for raw in json.loads(json_match.group())["items"]]
    except (KeyError, TypeError, ValueError, ArithmeticError, AttributeError) as error:
        raise InvoiceParseError(f"The AI answer is not a valid invoice: {error!r}") from error
    if not items:
        raise InvoiceParseError("The AI found no items with prices")
    return items, result.get("cost") or 0


def _line_item(raw: dict) -> LineItem:
    quantity, price = Decimal(str(raw["quantity"])), Decimal(str(raw["unit_price_kzt"]))
    if not (quantity.is_finite() and quantity >= 1 and quantity == int(quantity)):
        raise ValueError(f"bad quantity {quantity}")
    if not (price.is_finite() and price > 0):
        raise ValueError(f"bad price {price}")
    return LineItem(description=str(raw["description"]), quantity=int(quantity), unit_price_kzt=price)


async def generate_receipt_text(
    invoice_id: str,
    merchant_name: str,
    items: list[LineItem],
    total_kzt: Decimal,
    total_zec: Decimal,
    payment_zec: Decimal,
) -> str:
    """Generate a human-readable receipt using AI."""
    items_text = "\n".join(
        f"  - {it.description} x{it.quantity} @ {it.unit_price_kzt} KZT"
        for it in items
    )
    prompt = RECEIPT_PROMPT.format(
        invoice_id=invoice_id,
        merchant_name=merchant_name,
        items_text=items_text,
        total_kzt=total_kzt,
        total_zec=total_zec,
        payment_zec=payment_zec,
    )
    try:
        result = await infer(prompt)
        return result.get("description") or "Payment confirmed. Thank you!"
    except OverpayError:
        return f"Payment of {payment_zec} ZEC confirmed for invoice #{invoice_id}. Thank you for using ZecPay AI!"
