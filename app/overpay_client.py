"""Overpay inference API client.

Places an order on the Overpay inference listing, waits for the result,
and returns the AI-generated text.
"""

from __future__ import annotations

import json
import asyncio
from typing import Any, Awaitable, Callable

import httpx

from app.config import OVERPAY_BASE_URL, OVERPAY_TOKEN, OVERPAY_INFERENCE_LISTING, AI_MODEL, AI_MODELS


class OverpayError(Exception):
    pass


# Called with what each finished order cost (US cents), so the app can show what it spent on AI.
charge_listeners: list[Callable[[float], Awaitable[None]]] = []


async def infer(prompt: str, *, model: str = AI_MODEL, token: str = OVERPAY_TOKEN) -> dict[str, Any]:
    """Send a prompt to Overpay inference and return the parsed result. Raises OverpayError."""
    try:
        return await _infer(prompt, model, token)
    except (httpx.HTTPError, json.JSONDecodeError) as error:
        raise OverpayError(f"Overpay is not reachable: {error!r}") from error


async def _infer(prompt: str, model: str, token: str) -> dict[str, Any]:
    if not token:
        raise OverpayError("OVERPAY_TOKEN is not configured")

    buyer_note = json.dumps({"model": model, "prompt": prompt})

    async with httpx.AsyncClient(timeout=60) as client:
        resp = await client.post(
            f"{OVERPAY_BASE_URL}/orders",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            json={
                "listing_id": OVERPAY_INFERENCE_LISTING,
                "buyer_note": buyer_note,
                "pay": "merchant_credits",
            },
        )
        if resp.status_code not in (200, 201):
            raise OverpayError(f"Order placement failed: {resp.status_code} {resp.text}")

        order = _order(resp.json())
        order_id = order.get("id")
        if not order_id:
            raise OverpayError(f"No order id in response: {order}")

        delivered = order.get("delivered_content")
        if delivered:
            return await _delivered(delivered)

        _raise_if_rejected(order)
        for _ in range(60):
            await asyncio.sleep(1)
            poll = await client.get(
                f"{OVERPAY_BASE_URL}/orders/{order_id}",
                headers={"Authorization": f"Bearer {token}"},
            )
            if poll.status_code != 200:
                continue
            data = _order(poll.json())
            _raise_if_rejected(data)
            delivered = data.get("delivered_content")
            if delivered:
                return await _delivered(delivered)

        raise OverpayError("Inference timed out after 60 seconds")


async def infer_with_backup(prompt: str, *, models: tuple[str, ...] = AI_MODELS) -> dict[str, Any]:
    """Try each model in turn. Overpay does not charge for a rejected order."""
    failure = OverpayError("No AI model is configured")
    for model in models:
        try:
            result = await infer(prompt, model=model)
            if not result.get("error"):
                return result
            failure = OverpayError(f"{model} returned an error")
        except OverpayError as e:
            failure = OverpayError(f"{model}: {e}")
    raise failure


def _raise_if_rejected(order: dict[str, Any]) -> None:
    if order.get("fulfillment_status") == "rejected":
        rejection = order.get("rejection") or {}
        reason = ": ".join(filter(None, (rejection.get("reason_code"), rejection.get("message"))))
        raise OverpayError(f"Overpay rejected the order: {reason or 'no reason given'}")


async def _delivered(delivered: Any) -> dict[str, Any]:
    result = _parse_delivery(delivered)
    for listener in charge_listeners:
        await listener(result["cost"] or 0)
    return result


def _order(body: dict[str, Any]) -> dict[str, Any]:
    """The API wraps the order in "data"."""
    return body.get("data", body)


def _parse_delivery(delivered: Any) -> dict[str, Any]:
    if isinstance(delivered, str):
        try:
            delivered = json.loads(delivered)
        except json.JSONDecodeError:
            return {"description": delivered, "cost": 0}
    return {
        "description": delivered.get("description", ""),
        "model": delivered.get("model", ""),
        "cost": delivered.get("charged_cents", 0),
        "usage": delivered.get("usage", {}),
        "error": delivered.get("error", False),
    }
