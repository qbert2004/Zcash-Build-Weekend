"""Tests for AI service fallback parsing."""

from decimal import Decimal

from app.ai_service import _fallback_parse


def test_fallback_parse_with_kzt():
    items = _fallback_parse("2 coffees at 1200 KZT each")
    assert len(items) == 1
    assert items[0].unit_price_kzt == Decimal("1200")


def test_fallback_parse_with_tenge():
    items = _fallback_parse("Оплата 5000 тенге")
    assert len(items) == 1
    assert items[0].unit_price_kzt == Decimal("5000")


def test_fallback_parse_with_symbol():
    items = _fallback_parse("Товар за 3500 ₸")
    assert len(items) == 1
    assert items[0].unit_price_kzt == Decimal("3500")


def test_fallback_parse_no_price():
    items = _fallback_parse("some random text without prices")
    assert len(items) == 1
    assert items[0].unit_price_kzt == Decimal("1000")


def test_fallback_parse_description_truncated():
    long_desc = "x" * 200
    items = _fallback_parse(long_desc)
    assert len(items[0].description) <= 100
