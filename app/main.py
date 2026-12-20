"""ZecPay AI — AI-powered merchant checkout for Zcash.

Built for Zcash Build Weekend 2026.
Overpay challenge + Payments, Finance & Commerce category.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from dataclasses import asdict
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

_APP_DIR = Path(__file__).resolve().parent

from app import database as db
from app import overpay_client, payments, refunds, report, zecd_client
from app.ai_service import AiUnavailable, InvoiceParseError, generate_receipt_text, parse_invoice_description
from app.config import (
    AI_PACK_INVOICES, AI_PACK_PRICE_ZEC, AI_TRIAL_INVOICES, DEMO_MODE, INVOICE_TTL_MINUTES,
    OVERPAY_TOKEN, PAYMENT_POLL_SECONDS, ZEC_MIN_CONFIRMATIONS, ZECD_ZECPAY_WALLET,
)
from app.exchange import RateUnavailable, get_zec_kzt_rate, kzt_to_zec
from app.models import CreateInvoiceRequest, InvoiceData, InvoiceStatus, LineItem
from app.zcash_utils import (
    build_zip321_uri,
    generate_invoice_id,
    generate_invoice_memo,
    generate_qr_base64,
)


async def _watch_payments() -> None:
    """Ask the wallet about invoices regularly, so the time each payment was first seen
    is recorded even when no page is open. That time decides whether it beat the expiry."""
    while True:
        await asyncio.sleep(PAYMENT_POLL_SECONDS)
        try:
            await payments.refresh_all()
            await refunds.refresh()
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
templates.env.filters["zec"] = "{:.8f}".format  # never 1E-8

# Longer text would not fit in the payment QR code or is not a sale description.
_MAX_NAME, _MAX_DESCRIPTION = 60, 2000
_MAX_TOTAL_KZT = Decimal("1000000000")
templates.env.globals.update(max_name=_MAX_NAME, max_description=_MAX_DESCRIPTION,
                             min_confirmations=ZEC_MIN_CONFIRMATIONS)

_RATE_MESSAGE = "The ZEC exchange rate is unavailable, so no invoice was created. Please try again shortly."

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


@app.exception_handler(RateUnavailable)
async def rate_unavailable(request: Request, error: RateUnavailable):
    print(f"Rate error: {error}")
    if request.url.path.startswith("/api/"):
        return JSONResponse({"error": _RATE_MESSAGE}, status_code=503)
    return _render(request, "error.html", {"message": _RATE_MESSAGE}, status_code=503)


def _wallet_message(error: zecd_client.WalletError) -> str:
    if isinstance(error, zecd_client.SpendingWalletError):
        return str(error)
    return "The Zcash wallet is unavailable. No payment status was changed. Please try again shortly."


def _render(request: Request, name: str, context: dict | None = None, status_code: int = 200):
    ctx = context or {}
    return templates.TemplateResponse(request, name, context=ctx, status_code=status_code)


async def _refresh_or_explain() -> str | None:
    """Ask the wallet about every invoice and refund. If it is down, return the warning to show."""
    try:
        await payments.refresh_all()
        await refunds.refresh()
    except zecd_client.WalletError as error:
        print(f"Wallet error: {error}")
        return _wallet_message(error)
    return None


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    wallet_error = await _refresh_or_explain()
    invoices = await db.list_invoices()
    return _render(request, "index.html", {
        "invoices": invoices,
        "checks": {row.invoice.id: row for row in report.make_rows(invoices, await db.list_refunds())},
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
    return _create_page(request)


def _create_page(request: Request, form: dict | None = None, error: str | None = None,
                 ask_total: bool = False, status_code: int = 200):
    """The invoice form. After an error it keeps what the merchant typed."""
    return _render(request, "create.html", {
        "form": form or {"merchant_name": "Campus Cafe"}, "error": error, "ask_total": ask_total,
    }, status_code=status_code)


@app.post("/create")
async def create_invoice(
    request: Request,
    merchant_name: str = Form(default="My Store"),
    description: str = Form(...),
    customer_name: str = Form(default=""),
    total_kzt: str = Form(default=""),
):
    merchant_name, customer_name = merchant_name.strip() or "My Store", customer_name.strip()
    description = description.strip()
    form = {"merchant_name": merchant_name, "customer_name": customer_name,
            "description": description, "total_kzt": total_kzt}

    def refuse(error: str, status_code: int, ask_total: bool = False):
        return _create_page(request, form, error, ask_total or bool(total_kzt), status_code)

    if max(len(merchant_name), len(customer_name)) > _MAX_NAME:
        return refuse(f"Names can be at most {_MAX_NAME} characters.", 400)
    if not 3 <= len(description) <= _MAX_DESCRIPTION:
        return refuse(f"The description must be 3 to {_MAX_DESCRIPTION} characters.", 400)
    total = None
    if total_kzt.strip():
        try:
            total = Decimal("".join(total_kzt.split()))  # "1 500" is fine, "1,500" is ambiguous
        except InvalidOperation:
            total = Decimal("0")
        if not (total.is_finite() and 1 <= total <= _MAX_TOTAL_KZT):
            return refuse("Enter the total in tenge as a number, for example 1500.", 400)

    # Ask for the rate and the wallet first: if either is down, fail before spending AI credits.
    try:
        rate = await get_zec_kzt_rate()
    except RateUnavailable as error:
        print(f"Rate error: {error}")
        return refuse(_RATE_MESSAGE, 503)
    address = await _new_address()
    # Without AI the merchant enters the total. The app never guesses a price.
    if total is not None:
        items, ai_cost = [LineItem(description=description, quantity=1, unit_price_kzt=total)], 0.0
    elif (await db.ai_account(AI_TRIAL_INVOICES)).left > 0:
        try:
            items, ai_cost = await parse_invoice_description(description)
        except AiUnavailable as error:
            print(f"AI error: {error}")
            return refuse("The AI service is not answering, so no invoice was created. Enter the total "
                          "yourself, or try again later.", 503, ask_total=True)
        except InvoiceParseError as error:
            print(f"AI error: {error}")
            return refuse("The AI could not read the prices, so no invoice was created. Add a price to "
                          "every item and try again, or enter the total yourself.", 422, ask_total=True)
        if sum(item.unit_price_kzt * item.quantity for item in items) > _MAX_TOTAL_KZT:
            return refuse("The AI read an unusually large total. Enter the total yourself.", 422, ask_total=True)
    else:
        return refuse("No AI invoices are left. Enter the total yourself, or buy a pack on the dashboard.",
                      422, ask_total=True)
    invoice = await _issue_invoice(
        address, items, merchant_name, customer_name or None, ai_cost=ai_cost, ai_used=ai_cost > 0,
        zec_kzt_rate=rate,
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
    wallet_error = None
    made = await db.list_refunds(invoice_id)
    if any(refund.status in ("prepared", "sent") for refund in made):
        wallet_error = await _refresh_or_explain()
        invoice, made = await db.get_invoice(invoice_id), await db.list_refunds(invoice_id)
    unpaid = next((refund for refund in made if refund.status == "prepared"), None)
    return _render(request, "invoice.html", {
        "invoice": invoice,
        "expired": _is_expired(invoice),
        "check": payments.reconcile(invoice),
        "to_settle": report.make_rows([invoice], made)[0].to_settle,
        "refunds": made,
        "refunds_open": any(refund.status in ("prepared", "sent") for refund in made),
        "unpaid_refund": unpaid,
        "unpaid_request": refunds.payment_request(unpaid) if unpaid else None,
        "refund_available": refunds.available(invoice, made),
        "refund_suggested": refunds.suggested(invoice, made),
        "refunded_too_much": refunds.total(made, "sent", "confirmed") > refunds.confirmed_money(invoice),
        "wallet_error": wallet_error,
    })


@app.exception_handler(refunds.RefundError)
async def refund_refused(request: Request, error: refunds.RefundError):
    return _render(request, "error.html", {"message": str(error)}, status_code=400)


@app.post("/invoice/{invoice_id}/refund-address")
async def set_refund_address(request: Request, invoice_id: str, address: str = Form(""), page: str = Form("checkout")):
    invoice = await db.get_invoice(invoice_id)
    if DEMO_MODE or not invoice:
        return _render(request, "error.html", {"message": "Invoice not found"}, status_code=404)
    await refunds.set_address(invoice, address)
    return RedirectResponse(url=f"/{'invoice' if page == 'invoice' else 'checkout'}/{invoice_id}", status_code=303)


@app.post("/invoice/{invoice_id}/refund")
async def prepare_refund(request: Request, invoice_id: str, amount: str = Form("")):
    """Prepare a payment link. The shop pays it from its own wallet: this site cannot spend."""
    if not await db.get_invoice(invoice_id):
        return _render(request, "error.html", {"message": "Invoice not found"}, status_code=404)
    await payments.refresh_all()
    await refunds.refresh()
    await refunds.prepare(await db.get_invoice(invoice_id), amount)
    return RedirectResponse(url=f"/invoice/{invoice_id}#refund", status_code=303)


@app.post("/invoice/{invoice_id}/refund/{refund_id}/cancel")
async def cancel_refund(invoice_id: str, refund_id: str):
    await refunds.cancel(invoice_id, refund_id)
    return RedirectResponse(url=f"/invoice/{invoice_id}#refund", status_code=303)


@app.get("/checkout/{invoice_id}", response_class=HTMLResponse)
async def checkout(request: Request, invoice_id: str):
    invoice = await db.get_invoice(invoice_id)
    if not invoice:
        return _render(request, "error.html", {"message": "Invoice not found"}, status_code=404)
    return _render(request, "checkout.html", {
        "invoice": invoice,
        "expired": _is_expired(invoice),
        "ttl_minutes": INVOICE_TTL_MINUTES,
        "refunds": await db.list_refunds(invoice_id),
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

    made = await db.list_refunds(invoice_id)
    return _render(request, "receipt.html", {
        "invoice": invoice,
        "receipt_text": receipt_text,
        "check": payments.reconcile(invoice),
        "to_settle": report.make_rows([invoice], made)[0].to_settle,
        "refunds": made,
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


@app.get("/report", response_class=HTMLResponse)
async def view_report(request: Request, period: str = "today"):
    wallet_error = await _refresh_or_explain()
    return _render(request, "report.html", {
        "report": await report.build(period if period in report.PERIODS else "today"),
        "periods": report.PERIODS,
        "wallet_error": wallet_error,
    })


@app.get("/report.csv")
async def download_report(period: str = "today", excel: bool = False):
    stale = "-may-be-out-of-date" if await _refresh_or_explain() else ""
    period = period if period in report.PERIODS else "today"
    name = f"report-{payments.now().astimezone(report.KAZAKHSTAN):%Y-%m-%d}-{period}{stale}.csv"
    return Response(
        report.to_csv(await report.build(period), excel).encode("utf-8"), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@app.get("/api/rate")
async def api_rate():
    rate = await get_zec_kzt_rate()
    return {"zec_kzt": str(rate)}
