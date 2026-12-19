"""The Overpay response format, as returned by the live API on 19 December 2026."""

import asyncio
import json

import httpx

from app import overpay_client


def test_order_wrapped_in_data_is_read(monkeypatch):
    delivered = json.dumps({"description": "hello", "charged_cents": 1})

    def handler(request):
        if request.method == "POST":
            return httpx.Response(201, json={"data": {"id": "order1", "delivered_content": None}})
        assert request.url.path.endswith("/orders/order1")
        return httpx.Response(200, json={"data": {"id": "order1", "delivered_content": delivered}})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(overpay_client.httpx, "AsyncClient",
                        lambda **_: real_client(transport=httpx.MockTransport(handler)))

    async def no_wait(_seconds):
        pass

    monkeypatch.setattr(overpay_client.asyncio, "sleep", no_wait)
    charges = []

    async def listener(cents):
        charges.append(cents)

    monkeypatch.setattr(overpay_client, "charge_listeners", [listener])
    result = asyncio.run(overpay_client.infer("hi", token="test"))
    assert (result["description"], result["cost"]) == ("hello", 1)
    assert charges == [1]  # every finished order is reported, so AI spending can be shown
