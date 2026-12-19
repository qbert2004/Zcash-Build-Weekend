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
from app import payments, zecd_client
from app.ai_service import parse_invoice_description, generate_receipt_text
from app.config import (
    DEMO_MODE, INVOICE_TTL_MINUTES, OVERPAY_TOKEN, PAYMENT_POLL_SECONDS, SERVICE_FEE_PERCENT,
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
    watcher = asyncio.create_task(_watch_payments()) if PAYMENT_POLL_SECONDS else None
    yield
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
    items, ai_cost = await parse_invoice_description(description)
    invoice = await _issue_invoice(address, items, merchant_name, customer_name or None, ai_cost)
    return RedirectResponse(url=f"/invoice/{invoice.id}", status_code=303)


async def _new_address() -> str:
    return _DEMO_ADDRESS if DEMO_MODE else await zecd_client.new_address()


async def _issue_invoice(
    address: str, items: list[LineItem], merchant_name: str, customer_name: str | None, ai_cost: float,
) -> InvoiceData:
    """Price the items at today's rate, hold that rate for INVOICE_TTL_MINUTES, and save."""
    total_kzt = sum(item.unit_price_kzt * item.quantity for item in items)

    zec_kzt_rate = await get_zec_kzt_rate()
    total_zec = kzt_to_zec(total_kzt, zec_kzt_rate)

    fee_pct = Decimal(str(SERVICE_FEE_PERCENT)) / Decimal("100")
    service_fee_zec = (total_zec * fee_pct).quantize(Decimal("0.00000001"))
    payment_zec = total_zec + service_fee_zec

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
        total_zec=total_zec,
        zec_kzt_rate=zec_kzt_rate,
        service_fee_zec=service_fee_zec,
        payment_zec=payment_zec,
        payment_uri=payment_uri,
        qr_code=qr_code,
        memo=memo,
        address=address,
        status=InvoiceStatus.PENDING,
        created_at=created_at.isoformat(),
        expires_at=(created_at + timedelta(minutes=INVOICE_TTL_MINUTES)).isoformat(),
        ai_cost_cents=ai_cost,
    )
    await db.save_invoice(invoice)
    return invoice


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
    renewed = await _issue_invoice(
        await _new_address(), invoice.items, invoice.merchant_name, invoice.customer_name, 0.0,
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

    receipt_text = await generate_receipt_text(
        invoice_id=invoice.id,
        merchant_name=invoice.merchant_name,
        items=invoice.items,
        total_kzt=invoice.total_kzt,
        total_zec=invoice.total_zec,
        fee_zec=invoice.service_fee_zec,
        payment_zec=invoice.payment_zec,
    )

    return _render(request, "receipt.html", {
        "invoice": invoice,
        "receipt_text": receipt_text,
    })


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
