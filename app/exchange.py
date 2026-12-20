"""KZT-to-ZEC exchange rate fetching."""

from __future__ import annotations

import time
from decimal import Decimal, InvalidOperation

import httpx

_COINGECKO_URL = "https://api.coingecko.com/api/v3/simple/price"
_MAX_AGE_SECONDS = 600  # a recent rate may be reused if CoinGecko stops answering
_last_rate: tuple[Decimal, float] | None = None


class RateUnavailable(Exception):
    """No current rate. Pricing an invoice with an old one could overcharge the customer."""


async def get_zec_kzt_rate() -> Decimal:
    """Current ZEC price in KZT, or one at most 10 minutes old. Raises RateUnavailable."""
    global _last_rate
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(_COINGECKO_URL, params={"ids": "zcash", "vs_currencies": "kzt"})
            resp.raise_for_status()
            rate = Decimal(str(resp.json()["zcash"]["kzt"]))
        if not (rate.is_finite() and rate > 0):
            raise ValueError(f"bad rate {rate}")
    except (httpx.HTTPError, ValueError, KeyError, TypeError, InvalidOperation) as error:
        if _last_rate and time.monotonic() - _last_rate[1] <= _MAX_AGE_SECONDS:
            return _last_rate[0]
        raise RateUnavailable(f"CoinGecko gave no rate: {error!r}") from error
    _last_rate = (rate, time.monotonic())
    return rate


def kzt_to_zec(kzt_amount: Decimal, zec_kzt_rate: Decimal) -> Decimal:
    """Convert KZT amount to ZEC."""
    if zec_kzt_rate <= 0:
        raise ValueError("Invalid exchange rate")
    return (kzt_amount / zec_kzt_rate).quantize(Decimal("0.00000001"))
