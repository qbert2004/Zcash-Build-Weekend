import asyncio
import json

import httpx
import pytest

from thirdkey import overpay_client as oc


def serve(monkeypatch, outcome):
    """`outcome` maps a model to the order fields returned when it is polled."""
    orders, asked = {}, []

    def handler(request):
        if request.method == "POST":
            model = json.loads(json.loads(request.content)["buyer_note"])["model"]
            asked.append(model)
            orders[str(len(asked))] = outcome[model]
            return httpx.Response(201, json={"data": {"id": str(len(asked))}})
        return httpx.Response(200, json={"data": orders[request.url.path.rsplit("/", 1)[1]]})

    real = httpx.AsyncClient
    monkeypatch.setattr(oc.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))

    async def no_wait(_):
        pass
    monkeypatch.setattr(oc.asyncio, "sleep", no_wait)
    real_infer = oc.infer
    monkeypatch.setattr(oc, "infer", lambda prompt, model: real_infer(prompt, model=model, token="t"))
    return asked


REJECTED = {"fulfillment_status": "rejected", "rejection": {"reason_code": "upstream_unavailable"}}
OK = {"fulfillment_status": "delivered", "delivered_content": {"description": "hi", "model": "b"}}


def test_rejected_model_falls_back(monkeypatch):
    asked = serve(monkeypatch, {"a": REJECTED, "b": OK})
    result = asyncio.run(oc.infer_with_backup("x", models=("a", "b")))
    assert result["description"] == "hi" and asked == ["a", "b"]


def test_all_rejected_is_an_error(monkeypatch):
    serve(monkeypatch, {"a": REJECTED, "b": REJECTED})
    with pytest.raises(oc.OverpayError, match="upstream_unavailable"):
        asyncio.run(oc.infer_with_backup("x", models=("a", "b")))
