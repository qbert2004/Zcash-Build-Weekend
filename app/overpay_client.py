"""Overpay inference API client.

Places an order on the Overpay inference listing, waits for the result,
and returns the AI-generated text.
"""

from __future__ import annotations

import json
import asyncio
from typing import Any

import httpx

from app.config import OVERPAY_BASE_URL, OVERPAY_TOKEN, OVERPAY_INFERENCE_LISTING, AI_MODEL, AI_MODELS


class OverpayError(Exception):
    pass


async def infer(prompt: str, *, model: str = AI_MODEL, token: str = OVERPAY_TOKEN) -> dict[str, Any]:
    """Send a prompt to Overpay inference and return the parsed result."""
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

        order = resp.json()
        data = order.get("data", order)
        order_id = data.get("id") or order.get("id")
        if not order_id:
            raise OverpayError(f"No order id in response: {order}")

        delivered = data.get("delivered_content") or order.get("delivered_content")
        if delivered:
            return _parse_delivery(delivered)

        _raise_if_rejected(data)
        for _ in range(60):
            await asyncio.sleep(1)
            poll = await client.get(
                f"{OVERPAY_BASE_URL}/orders/{order_id}",
                headers={"Authorization": f"Bearer {token}"},
            )
            if poll.status_code != 200:
                continue
            poll_body = poll.json()
            poll_data = poll_body.get("data", poll_body)
            delivered = poll_data.get("delivered_content")
            if delivered:
                return _parse_delivery(delivered)
            _raise_if_rejected(poll_data)

        raise OverpayError("Inference timed out after 60 seconds")


async def infer_with_backup(prompt: str, *, models: tuple[str, ...] = AI_MODELS) -> dict[str, Any]:
    """Try each model in turn. A rejected order is refunded by Overpay."""
    failure = OverpayError("No AI model is configured")
    for model in models:
        try:
            result = await infer(prompt, model=model)
            if not result.get("error"):
                return result
            failure = OverpayError(f"{model} returned an error")
        except (OverpayError, httpx.HTTPError) as e:
            failure = OverpayError(f"{model}: {e or type(e).__name__}")
    raise failure


def _raise_if_rejected(order: dict[str, Any]) -> None:
    if order.get("fulfillment_status") == "rejected":
        reason = (order.get("rejection") or {}).get("reason_code", "rejected")
        raise OverpayError(f"Order rejected: {reason}")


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
