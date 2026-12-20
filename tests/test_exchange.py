"""Tests for exchange rate utilities."""

from decimal import Decimal

from app.exchange import kzt_to_zec


def test_kzt_to_zec_basic():
    rate = Decimal("16450")  # 1 ZEC = 16450 KZT
    result = kzt_to_zec(Decimal("16450"), rate)
    assert result == Decimal("1.00000000")


def test_kzt_to_zec_small():
    rate = Decimal("16450")
    result = kzt_to_zec(Decimal("1200"), rate)
    assert result > Decimal("0")
    assert result < Decimal("1")


def test_kzt_to_zec_precision():
    rate = Decimal("16450")
    result = kzt_to_zec(Decimal("3200"), rate)
    assert len(str(result).split(".")[-1]) <= 8


def test_kzt_to_zec_zero():
    rate = Decimal("16450")
    result = kzt_to_zec(Decimal("0"), rate)
    assert result == Decimal("0.00000000")


def test_kzt_to_zec_invalid_rate():
    import pytest
    with pytest.raises(ValueError):
        kzt_to_zec(Decimal("1000"), Decimal("0"))


def test_rate_is_live_or_recent_but_never_invented(monkeypatch):
    import asyncio

    import httpx
    import pytest

    from app import exchange

    answer = {"response": httpx.Response(200, json={"zcash": {"kzt": 312000}})}
    real_client = httpx.AsyncClient
    monkeypatch.setattr(exchange.httpx, "AsyncClient", lambda **_: real_client(
        transport=httpx.MockTransport(lambda _request: answer["response"])))
    clock = {"now": 1000.0}
    monkeypatch.setattr(exchange.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(exchange, "_last_rate", None)

    def rate():
        return asyncio.run(exchange.get_zec_kzt_rate())

    assert rate() == Decimal("312000")
    answer["response"] = httpx.Response(429)
    assert rate() == Decimal("312000")
    clock["now"] += 601
    for bad in (httpx.Response(429), httpx.Response(200, json={}), httpx.Response(200, json={"zcash": {"kzt": 0}})):
        answer["response"] = bad
        with pytest.raises(exchange.RateUnavailable):
            rate()
