"""Tests for Zcash utilities."""

from decimal import Decimal

from app.zcash_utils import (
    build_zip321_uri,
    encode_memo_base64,
    generate_invoice_id,
    generate_invoice_memo,
    generate_qr_base64,
    validate_zcash_address,
)


def test_zip321_uri_basic():
    uri = build_zip321_uri(
        address="t1exampleaddress1234567890abcdef",
        amount_zec=Decimal("0.01"),
    )
    assert uri.startswith("zcash:t1exampleaddress1234567890abcdef?amount=0.01")


def test_zip321_uri_with_memo():
    uri = build_zip321_uri(
        address="t1exampleaddress1234567890abcdef",
        amount_zec=Decimal("1.5"),
        memo="Test payment",
    )
    assert "memo=" in uri
    assert "amount=1.50000000" in uri


def test_zip321_uri_with_all_params():
    uri = build_zip321_uri(
        address="t1exampleaddress1234567890abcdef",
        amount_zec=Decimal("0.001"),
        memo="Invoice #123",
        label="My Store",
        message="Thank you",
    )
    assert "label=My%20Store" in uri
    assert "message=Thank%20you" in uri


def test_encode_memo_base64():
    encoded = encode_memo_base64("Hello Zcash")
    assert isinstance(encoded, str)
    assert len(encoded) > 0


def test_generate_invoice_id():
    id1 = generate_invoice_id()
    id2 = generate_invoice_id()
    assert len(id1) == 12
    assert id1 != id2
    assert id1.isalnum()


def test_generate_invoice_memo():
    memo = generate_invoice_memo("ABC123", "Campus Cafe")
    assert "ABC123" in memo
    assert "Campus Cafe" in memo


def test_generate_qr_base64():
    qr = generate_qr_base64("zcash:t1test?amount=0.01")
    assert qr.startswith("data:image/png;base64,")
    assert len(qr) > 100


def test_validate_zcash_address_transparent():
    assert validate_zcash_address("t1Hsc1LR8yKnbbe3twRp88p6vFfC87hPDFN") is True


def test_validate_zcash_address_empty():
    assert validate_zcash_address("") is False


def test_validate_zcash_address_short():
    assert validate_zcash_address("t1abc") is False
