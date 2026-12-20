"""The AI answer becomes an invoice only if every quantity and price is valid."""

import asyncio
import json
from decimal import Decimal

import pytest

from app import ai_service
from app.ai_service import InvoiceParseError, parse_invoice_description
from app.overpay_client import OverpayError


def parse(monkeypatch, answer):
    async def infer(_prompt):
        if isinstance(answer, Exception):
            raise answer
        return {"description": answer, "cost": 0.02}

    monkeypatch.setattr(ai_service, "infer", infer)
    return asyncio.run(parse_invoice_description("a sale"))


def item(**changes):
    return {"description": "Cookie", "quantity": 2, "unit_price_kzt": 300, **changes}


def test_items_are_read(monkeypatch):
    items, cost = parse(monkeypatch, "Here it is:\n" + json.dumps(
        {"items": [item(description="Americano", quantity=1, unit_price_kzt=900), item()]}))
    assert sum(i.unit_price_kzt * i.quantity for i in items) == Decimal("1500")
    assert cost == 0.02


@pytest.mark.parametrize("answer", [
    OverpayError("rejected"),
    "", None, "Sorry, I cannot help", "{broken", "{}",
    json.dumps({"items": []}),
    json.dumps({"items": None}),
    json.dumps({"items": ["Cookie"]}),
    json.dumps({"items": [item(), item(unit_price_kzt=0)]}),
    json.dumps({"items": [item(unit_price_kzt=-5)]}),
    json.dumps({"items": [item(unit_price_kzt=None)]}),
    json.dumps({"items": [item(unit_price_kzt=float("nan"))]}),
    json.dumps({"items": [item(quantity=0)]}),
    json.dumps({"items": [item(quantity=1.5)]}),
    json.dumps({"items": [{"description": "Cookie", "quantity": 1}]}),
])
def test_no_price_is_ever_invented(monkeypatch, answer):
    with pytest.raises(InvoiceParseError):
        parse(monkeypatch, answer)
