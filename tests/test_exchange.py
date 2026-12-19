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
