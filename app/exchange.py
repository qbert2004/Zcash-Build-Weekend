"""KZT-to-ZEC exchange rate fetching."""

from __future__ import annotations

from decimal import Decimal

import httpx

_COINGECKO_URL = "https://api.coingecko.com/api/v3/simple/price"
_FALLBACK_ZEC_USD = Decimal("35.00")
_FALLBACK_USD_KZT = Decimal("470.00")


async def get_zec_kzt_rate() -> Decimal:
    """Fetch current ZEC price in KZT. Falls back to estimates on failure."""
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                _COINGECKO_URL,
                params={"ids": "zcash", "vs_currencies": "kzt"},
            )
            if resp.status_code == 200:
                data = resp.json()
                price = data.get("zcash", {}).get("kzt")
                if price and float(price) > 0:
                    return Decimal(str(price))
    except Exception:
        pass

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                _COINGECKO_URL,
                params={"ids": "zcash", "vs_currencies": "usd"},
            )
            if resp.status_code == 200:
                data = resp.json()
                zec_usd = data.get("zcash", {}).get("usd")
                if zec_usd and float(zec_usd) > 0:
                    return Decimal(str(zec_usd)) * _FALLBACK_USD_KZT
    except Exception:
        pass

    return _FALLBACK_ZEC_USD * _FALLBACK_USD_KZT


def kzt_to_zec(kzt_amount: Decimal, zec_kzt_rate: Decimal) -> Decimal:
    """Convert KZT amount to ZEC."""
    if zec_kzt_rate <= 0:
        raise ValueError("Invalid exchange rate")
    return (kzt_amount / zec_kzt_rate).quantize(Decimal("0.00000001"))
