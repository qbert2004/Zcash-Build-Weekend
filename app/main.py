"""ZecPay AI — AI-powered merchant checkout for Zcash.

Built for Zcash Build Weekend 2026.
Overpay challenge + Payments, Finance & Commerce category.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

_APP_DIR = Path(__file__).resolve().parent

from app import database as db
from app.ai_service import parse_invoice_description, generate_receipt_text
from app.config import ZEC_MERCHANT_ADDRESS, SERVICE_FEE_PERCENT, OVERPAY_TOKEN
from app.exchange import get_zec_kzt_rate, kzt_to_zec
from app.models import CreateInvoiceRequest, InvoiceData, InvoiceStatus
from app.zcash_utils import (
    build_zip321_uri,
    generate_invoice_id,
    generate_invoice_memo,
    generate_qr_base64,
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await db.init_db()
    yield


app = FastAPI(title="ZecPay AI", version="1.0.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(_APP_DIR / "static")), name="static")
templates = Jinja2Templates(directory=str(_APP_DIR / "templates"))


def _render(request: Request, name: str, context: dict | None = None, status_code: int = 200):
    ctx = context or {}
    return templates.TemplateResponse(request, name, context=ctx, status_code=status_code)


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    invoices = await db.list_invoices()
    return _render(request, "index.html", {
        "invoices": invoices,
        "has_token": bool(OVERPAY_TOKEN),
        "has_address": bool(ZEC_MERCHANT_ADDRESS),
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
    items, ai_cost = await parse_invoice_description(description)

    total_kzt = sum(item.unit_price_kzt * item.quantity for item in items)

    zec_kzt_rate = await get_zec_kzt_rate()
    total_zec = kzt_to_zec(total_kzt, zec_kzt_rate)

    fee_pct = Decimal(str(SERVICE_FEE_PERCENT)) / Decimal("100")
    service_fee_zec = (total_zec * fee_pct).quantize(Decimal("0.00000001"))
    payment_zec = total_zec + service_fee_zec

    invoice_id = generate_invoice_id()
    memo = generate_invoice_memo(invoice_id, merchant_name)

    address = ZEC_MERCHANT_ADDRESS or "ztestsapling1exampleaddressplaceholder00000000000000000000000000000000000000000000000000"
    payment_uri = build_zip321_uri(
        address=address,
        amount_zec=payment_zec,
        memo=memo,
        label=merchant_name,
        message=f"Invoice #{invoice_id}",
    )
    qr_code = generate_qr_base64(payment_uri)

    invoice = InvoiceData(
        id=invoice_id,
        merchant_name=merchant_name,
        customer_name=customer_name or None,
        items=items,
        total_kzt=total_kzt,
        total_zec=total_zec,
        zec_kzt_rate=zec_kzt_rate,
        service_fee_zec=service_fee_zec,
        payment_zec=payment_zec,
        payment_uri=payment_uri,
        qr_code=qr_code,
        memo=memo,
        status=InvoiceStatus.PENDING,
        created_at=datetime.now(timezone.utc).isoformat(),
        ai_cost_cents=ai_cost,
    )

    await db.save_invoice(invoice)
    return RedirectResponse(url=f"/invoice/{invoice_id}", status_code=303)


@app.get("/invoice/{invoice_id}", response_class=HTMLResponse)
async def view_invoice(request: Request, invoice_id: str):
    invoice = await db.get_invoice(invoice_id)
    if not invoice:
        return _render(request, "error.html", {"message": "Invoice not found"}, status_code=404)
    return _render(request, "invoice.html", {"invoice": invoice})


@app.get("/checkout/{invoice_id}", response_class=HTMLResponse)
async def checkout(request: Request, invoice_id: str):
    invoice = await db.get_invoice(invoice_id)
    if not invoice:
        return _render(request, "error.html", {"message": "Invoice not found"}, status_code=404)
    return _render(request, "checkout.html", {"invoice": invoice})


@app.post("/invoice/{invoice_id}/pay")
async def mark_paid(request: Request, invoice_id: str):
    """Simulate payment confirmation (testnet demo)."""
    invoice = await db.get_invoice(invoice_id)
    if not invoice:
        return RedirectResponse(url="/", status_code=303)

    await db.update_invoice_status(invoice_id, InvoiceStatus.PAID)
    return RedirectResponse(url=f"/receipt/{invoice_id}", status_code=303)


@app.get("/receipt/{invoice_id}", response_class=HTMLResponse)
async def receipt(request: Request, invoice_id: str):
    invoice = await db.get_invoice(invoice_id)
    if not invoice:
        return _render(request, "error.html", {"message": "Invoice not found"}, status_code=404)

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


@app.get("/api/rate")
async def api_rate():
    rate = await get_zec_kzt_rate()
    return {"zec_kzt": str(rate)}
