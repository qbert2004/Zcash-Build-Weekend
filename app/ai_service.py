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
- Keep descriptions concise but clear"""

RECEIPT_PROMPT = """Generate a brief, professional payment receipt for this invoice.

Invoice #{invoice_id}
Merchant: {merchant_name}
Items:
{items_text}
Total: {total_kzt} KZT = {total_zec} ZEC
Service fee: {fee_zec} ZEC
Payment: {payment_zec} ZEC

Write a short, friendly receipt confirmation (3-4 sentences) mentioning the merchant, total paid, and that it was a private Zcash payment. Do not use markdown. Keep it under 100 words."""


async def parse_invoice_description(description: str) -> tuple[list[LineItem], float]:
    """Parse a natural language description into structured line items.

    Returns (items, ai_cost_cents).
    Falls back to a single line item if AI parsing fails.
    """
    prompt = INVOICE_PARSE_PROMPT.format(description=description)

    try:
        result = await infer(prompt)
        text = result.get("description", "")
        cost = result.get("cost", 0)

        json_match = re.search(r"\{[\s\S]*\}", text)
        if not json_match:
            return _fallback_parse(description), 0

        data = json.loads(json_match.group())
        items = []
        for raw in data.get("items", []):
            items.append(LineItem(
                description=str(raw.get("description", "Item")),
                quantity=max(1, int(raw.get("quantity", 1))),
                unit_price_kzt=Decimal(str(max(0, float(raw.get("unit_price_kzt", 0))))),
            ))

        if not items:
            return _fallback_parse(description), cost

        return items, cost

    except (OverpayError, json.JSONDecodeError, KeyError, ValueError):
        return _fallback_parse(description), 0


async def generate_receipt_text(
    invoice_id: str,
    merchant_name: str,
    items: list[LineItem],
    total_kzt: Decimal,
    total_zec: Decimal,
    fee_zec: Decimal,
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
        fee_zec=fee_zec,
        payment_zec=payment_zec,
    )
    try:
        result = await infer(prompt)
        return result.get("description", "Payment confirmed. Thank you!")
    except OverpayError:
        return f"Payment of {payment_zec} ZEC confirmed for invoice #{invoice_id}. Thank you for using ZecPay AI!"


def _fallback_parse(description: str) -> list[LineItem]:
    """Extract a price from text or return a placeholder item."""
    price_match = re.search(r"(\d[\d\s,.]*)\s*(?:kzt|тг|тенге|₸)", description, re.IGNORECASE)
    if price_match:
        price_str = price_match.group(1).replace(" ", "").replace(",", ".")
        try:
            price = Decimal(price_str)
            if price > 0:
                return [LineItem(description=description[:100], quantity=1, unit_price_kzt=price)]
        except Exception:
            pass

    return [LineItem(description=description[:100], quantity=1, unit_price_kzt=Decimal("1000"))]
