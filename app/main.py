"""ZecPay AI — AI-powered merchant checkout for Zcash.

Built for Zcash Build Weekend 2026.
Overpay challenge + Payments, Finance & Commerce category.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

_APP_DIR = Path(__file__).resolve().parent

from app import database as db
from app import overpay_client, payments, zecd_client
from app.ai_service import _fallback_parse, generate_receipt_text, parse_invoice_description
from app.config import (
    AI_PACK_INVOICES, AI_PACK_PRICE_ZEC, AI_TRIAL_INVOICES, DEMO_MODE, INVOICE_TTL_MINUTES,
    OVERPAY_TOKEN, PAYMENT_POLL_SECONDS, ZECD_ZECPAY_WALLET,
)
from app.exchange import get_zec_kzt_rate, kzt_to_zec
from app.models import CreateInvoiceRequest, InvoiceData, InvoiceStatus, LineItem
from app.zcash_utils import (
    build_zip321_uri,
    generate_invoice_id,
    generate_invoice_memo,
    generate_qr_base64,
)


async def _watch_payments() -> None:
    """Ask the wallet about open invoices regularly, so the time each payment was first seen
    is recorded even when no page is open. That time decides whether it beat the expiry."""
    while True:
        await asyncio.sleep(PAYMENT_POLL_SECONDS)
        try:
            await payments.refresh_unpaid()
        except zecd_client.WalletError as error:
            print(f"Wallet error: {error}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.init_db()
    overpay_client.charge_listeners.append(db.record_ai_spend)
    watcher = asyncio.create_task(_watch_payments()) if PAYMENT_POLL_SECONDS else None
    yield
    overpay_client.charge_listeners.remove(db.record_ai_spend)
    if watcher:
        watcher.cancel()
        with suppress(asyncio.CancelledError):
            await watcher


app = FastAPI(title="ZecPay AI", version="1.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(_APP_DIR / "static")), name="static")
templates = Jinja2Templates(directory=str(_APP_DIR / "templates"))
templates.env.globals["demo_mode"] = DEMO_MODE

# Shown in demo mode only, where no payment is expected. Not a real address.
_DEMO_ADDRESS = "demo-address-do-not-pay"


@app.exception_handler(zecd_client.WalletError)
async def wallet_unavailable(request: Request, error: zecd_client.WalletError):
    """Without the wallet we cannot know whether an invoice is paid, so never guess."""
    print(f"Wallet error: {error}")
    message = _wallet_message(error)
    if request.url.path.startswith("/api/"):
        return JSONResponse({"error": message}, status_code=503)
    return _render(request, "error.html", {"message": message}, status_code=503)


def _wallet_message(error: zecd_client.WalletError) -> str:
    if isinstance(error, zecd_client.SpendingWalletError):
        return str(error)
    return "The Zcash wallet is unavailable. No payment status was changed. Please try again shortly."


def _render(request: Request, name: str, context: dict | None = None, status_code: int = 200):
    ctx = context or {}
    return templates.TemplateResponse(request, name, context=ctx, status_code=status_code)


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    wallet_error = None
    try:
        await payments.refresh_unpaid()
    except zecd_client.WalletError as error:
        print(f"Wallet error: {error}")
        wallet_error = _wallet_message(error)
    invoices = await db.list_invoices()
    return _render(request, "index.html", {
        "invoices": invoices,
        "has_token": bool(OVERPAY_TOKEN),
        "wallet_error": wallet_error,
        "account": await db.ai_account(AI_TRIAL_INVOICES),
        "packs": await db.list_invoices(kind="ai_pack", limit=10),
        "pack_invoices": AI_PACK_INVOICES,
        "pack_price_zec": AI_PACK_PRICE_ZEC,
        "packs_on_sale": bool(ZECD_ZECPAY_WALLET),
    })


@app.get("/create", response_class=HTMLResponse)
async def create_form(request: Request):
    return _render(request, "create.html")


@app.post("/create")
async def create_invoice(
    request: Request,
    merchant_name: str = Form(default="My Store"),
    description: str = Form(...),
    customer_name: str = Form(default=""),
):
    # Ask the wallet first: if it is down, fail before spending AI credits.
    address = await _new_address()
    if (await db.ai_account(AI_TRIAL_INVOICES)).left > 0:
        items, ai_cost = await parse_invoice_description(description)
    else:
        # No AI invoices left: the simple parser is free, and the merchant is told why.
        items, ai_cost = _fallback_parse(description), 0.0
    invoice = await _issue_invoice(
        address, items, merchant_name, customer_name or None, ai_cost=ai_cost, ai_used=ai_cost > 0,
    )
    return RedirectResponse(url=f"/invoice/{invoice.id}", status_code=303)


async def _new_address(wallet: str | None = None) -> str:
    if DEMO_MODE:
        return _DEMO_ADDRESS
    return await (zecd_client.new_address(wallet) if wallet else zecd_client.new_address())


async def _issue_invoice(
    address: str,
    items: list[LineItem],
    merchant_name: str,
    customer_name: str | None,
    *,
    ai_cost: float = 0.0,
    ai_used: bool = False,
    kind: str = "sale",
    pack_invoices: int = 0,
    zec_kzt_rate: Decimal | None = None,
) -> InvoiceData:
    """Price the items at today's rate, hold that rate for INVOICE_TTL_MINUTES, and save."""
    total_kzt = sum(item.unit_price_kzt * item.quantity for item in items)
    zec_kzt_rate = zec_kzt_rate or await get_zec_kzt_rate()
    if kind == "ai_pack":
        payment_zec = AI_PACK_PRICE_ZEC  # priced in ZEC; the tenge amount is only shown
    else:
        payment_zec = kzt_to_zec(total_kzt, zec_kzt_rate)

    invoice_id = generate_invoice_id()
    memo = generate_invoice_memo(invoice_id, merchant_name)

    payment_uri = build_zip321_uri(
        address=address,
        amount_zec=payment_zec,
        memo=memo,
        label=merchant_name,
        message=f"Invoice #{invoice_id}",
    )
    qr_code = generate_qr_base64(payment_uri)

    created_at = payments.now()
    invoice = InvoiceData(
        id=invoice_id,
        merchant_name=merchant_name,
        customer_name=customer_name,
        items=items,
        total_kzt=total_kzt,
        total_zec=payment_zec,
        zec_kzt_rate=zec_kzt_rate,
        payment_zec=payment_zec,
        payment_uri=payment_uri,
        qr_code=qr_code,
        memo=memo,
        address=address,
        status=InvoiceStatus.PENDING,
        created_at=created_at.isoformat(),
        expires_at=(created_at + timedelta(minutes=INVOICE_TTL_MINUTES)).isoformat(),
        ai_cost_cents=ai_cost,
        kind=kind,
        ai_used=ai_used,
        pack_invoices=pack_invoices,
    )
    await db.save_invoice(invoice)
    return invoice


async def _issue_ai_pack() -> InvoiceData:
    """An invoice from ZecPay to the merchant, paid to ZecPay's wallet through this checkout."""
    address = await _new_address(ZECD_ZECPAY_WALLET)
    rate = await get_zec_kzt_rate()
    item = LineItem(
        description=f"ZecPay AI invoice pack: {AI_PACK_INVOICES} invoices parsed by AI",
        quantity=1,
        unit_price_kzt=(AI_PACK_PRICE_ZEC * rate).quantize(Decimal("0.01")),
    )
    return await _issue_invoice(
        address, [item], "ZecPay AI", None, kind="ai_pack",
        pack_invoices=AI_PACK_INVOICES, zec_kzt_rate=rate,
    )


@app.post("/ai-pack/buy")
async def buy_ai_pack(request: Request):
    if not ZECD_ZECPAY_WALLET:
        return _render(request, "error.html", {"message": "AI invoice packs are not on sale here."}, status_code=404)
    invoice = await _issue_ai_pack()
    return RedirectResponse(url=f"/checkout/{invoice.id}", status_code=303)


def _is_expired(invoice: InvoiceData) -> bool:
    """Past its expiry, even if the wallet has not been asked yet. The QR code is hidden then."""
    return invoice.status == InvoiceStatus.EXPIRED or (
        invoice.status == InvoiceStatus.PENDING
        and payments.now() > datetime.fromisoformat(invoice.expires_at)
    )


@app.post("/invoice/{invoice_id}/renew")
async def renew_invoice(request: Request, invoice_id: str):
    """Issue the same items again at today's rate, with a new address. No AI is used."""
    invoice = await db.get_invoice(invoice_id)
    if not invoice:
        return _render(request, "error.html", {"message": "Invoice not found"}, status_code=404)
    if not _is_expired(invoice):
        return RedirectResponse(url=f"/invoice/{invoice_id}", status_code=303)
    if invoice.kind == "ai_pack":
        renewed = await _issue_ai_pack()
    else:
        renewed = await _issue_invoice(
            await _new_address(), invoice.items, invoice.merchant_name, invoice.customer_name,
        )
    return RedirectResponse(url=f"/invoice/{renewed.id}", status_code=303)


@app.get("/invoice/{invoice_id}", response_class=HTMLResponse)
async def view_invoice(request: Request, invoice_id: str):
    invoice = await db.get_invoice(invoice_id)
    if not invoice:
        return _render(request, "error.html", {"message": "Invoice not found"}, status_code=404)
    return _render(request, "invoice.html", {"invoice": invoice, "expired": _is_expired(invoice)})


@app.get("/checkout/{invoice_id}", response_class=HTMLResponse)
async def checkout(request: Request, invoice_id: str):
    invoice = await db.get_invoice(invoice_id)
    if not invoice:
        return _render(request, "error.html", {"message": "Invoice not found"}, status_code=404)
    return _render(request, "checkout.html", {
        "invoice": invoice,
        "expired": _is_expired(invoice),
        "ttl_minutes": INVOICE_TTL_MINUTES,
    })


@app.post("/invoice/{invoice_id}/pay")
async def mark_paid(request: Request, invoice_id: str):
    """Simulate a payment. Available in demo mode only."""
    invoice = await db.get_invoice(invoice_id)
    if not DEMO_MODE or not invoice:
        return _render(request, "error.html", {"message": "Not found"}, status_code=404)
    if _is_expired(invoice):
        return RedirectResponse(url=f"/checkout/{invoice_id}", status_code=303)

    await db.mark_paid(invoice_id, txid=None)
    return RedirectResponse(url=f"/receipt/{invoice_id}", status_code=303)


@app.get("/receipt/{invoice_id}", response_class=HTMLResponse)
async def receipt(request: Request, invoice_id: str):
    invoice = await db.get_invoice(invoice_id)
    if not invoice:
        return _render(request, "error.html", {"message": "Invoice not found"}, status_code=404)
    if invoice.status != InvoiceStatus.PAID:
        return RedirectResponse(url=f"/checkout/{invoice_id}", status_code=303)

    receipt_text = invoice.receipt_text
    if not receipt_text:
        receipt_text = await _write_receipt(invoice)
        await db.save_receipt_text(invoice.id, receipt_text)

    return _render(request, "receipt.html", {
        "invoice": invoice,
        "receipt_text": receipt_text,
    })


async def _write_receipt(invoice: InvoiceData) -> str:
    """Written once and saved. Only an invoice that used an AI invoice gets an AI receipt."""
    if invoice.kind == "ai_pack":
        return (f"Thank you! {invoice.pack_invoices} AI invoices were added to your ZecPay account. "
                "You paid ZecPay directly in Zcash.")
    if not invoice.ai_used:
        return f"Payment of {invoice.payment_zec} ZEC received for invoice #{invoice.id}. Thank you!"
    return await generate_receipt_text(
        invoice_id=invoice.id,
        merchant_name=invoice.merchant_name,
        items=invoice.items,
        total_kzt=invoice.total_kzt,
        total_zec=invoice.total_zec,
        payment_zec=invoice.payment_zec,
    )


@app.get("/api/invoice/{invoice_id}")
async def api_get_invoice(invoice_id: str):
    invoice = await db.get_invoice(invoice_id)
    if not invoice:
        return {"error": "not found"}
    return invoice.model_dump(mode="json")


@app.get("/api/invoice/{invoice_id}/payment")
async def api_payment(invoice_id: str):
    """Polled by the checkout page. Asks the wallet and records a confirmed payment."""
    invoice = await db.get_invoice(invoice_id)
    if not invoice:
        return JSONResponse({"error": "not found"}, status_code=404)
    state = await payments.refresh(invoice)
    return {**asdict(state), "received": str(state.received), "late": str(state.late)}


@app.get("/api/rate")
async def api_rate():
    rate = await get_zec_kzt_rate()
    return {"zec_kzt": str(rate)}
