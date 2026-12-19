"""Zcash payment utilities: ZIP-321 URIs, QR codes, memo encoding."""

from __future__ import annotations

import base64
import io
import re
import uuid
from decimal import Decimal, ROUND_DOWN
from urllib.parse import quote

import qrcode
import qrcode.constants


def generate_invoice_memo(invoice_id: str, merchant_name: str = "ZecPay AI") -> str:
    """Human-readable memo for a payment, cut to the 512 bytes a Zcash memo can hold."""
    memo = f"ZecPay Invoice #{invoice_id} | {merchant_name}"
    return memo.encode("utf-8")[:512].decode("utf-8", errors="ignore")


def encode_memo_base64(memo: str) -> str:
    """Encode a UTF-8 memo as ZIP-321 requires: base64url without padding."""
    return base64.urlsafe_b64encode(memo.encode("utf-8")).decode("ascii").rstrip("=")


def build_zip321_uri(
    address: str,
    amount_zec: Decimal,
    memo: str | None = None,
    label: str | None = None,
    message: str | None = None,
) -> str:
    """Build a ZIP-321 payment request URI.

    Format: zcash:<address>?amount=<zec>&memo=<base64>&label=<label>&message=<msg>
    """
    amount_str = str(amount_zec.quantize(Decimal("0.00000001"), rounding=ROUND_DOWN))
    uri = f"zcash:{address}?amount={amount_str}"

    if memo:
        uri += f"&memo={encode_memo_base64(memo)}"
    if label:
        uri += f"&label={quote(label)}"
    if message:
        uri += f"&message={quote(message)}"
    return uri


def generate_qr_base64(data: str) -> str:
    """Generate a QR code and return it as a base64-encoded PNG data URI."""
    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=4,
    )
    qr.add_data(data)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/png;base64,{b64}"


def generate_invoice_id() -> str:
    return uuid.uuid4().hex[:12].upper()


def validate_zcash_address(address: str) -> bool:
    """Basic format validation for Zcash addresses."""
    if not address:
        return False
    # Transparent: t1/t3 (26-35 chars base58)
    if re.match(r"^t[13][a-km-zA-HJ-NP-Z1-9]{20,35}$", address):
        return True
    # Shielded sapling: zs (78 chars)
    if re.match(r"^zs[a-z0-9]{76}$", address):
        return True
    # Unified: u1 (variable length)
    if address.startswith("u1") and len(address) > 50:
        return True
    # Testnet transparent: tm
    if re.match(r"^tm[a-km-zA-HJ-NP-Z1-9]{20,35}$", address):
        return True
    # Testnet shielded
    if re.match(r"^ztestsapling[a-z0-9]+$", address):
        return True
    # Testnet unified
    if address.startswith("utest1") and len(address) > 50:
        return True
    return False
