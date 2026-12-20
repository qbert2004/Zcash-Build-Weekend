"""Website: public page, and the control panel for the two people who hold the other keys."""

from __future__ import annotations

import asyncio
import hmac
import logging
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.trustedhost import TrustedHostMiddleware

from thirdkey.demo import SCENARIOS, Demo
from thirdkey.policy import zec
from thirdkey.service import Service
from thirdkey.signer import SignerError
from thirdkey.store import PEOPLE, NotAllowed, Store

log = logging.getLogger(__name__)
HERE = Path(__file__).resolve().parent
COOKIE = "thirdkey_session"
PAGES = {"overview": "Overview", "payments": "Payments", "recipients": "Recipients",
         "rules": "Rules and fee", "log": "Activity log", "demo": "Attack lab"}
HOSTS = ["127.0.0.1", "localhost", "testserver"]


def sentence(event: str, data: dict) -> str:
    """One audit entry in plain words."""
    by = str(data.get("by", "")).capitalize()
    return {
        "reserved": f"Reserved {zec(data.get('zat', 0))} before signing",
        "signed": "ThirdKey signed the payment",
        "refused": f"ThirdKey refused {zec(data.get('zat', 0))}. {'. '.join(data.get('reasons', []))}",
        "frozen": f"{by} froze the key",
        "unfreeze_asked": f"{by} asked to turn the key on",
        "unfreeze_confirmed": f"{by} confirmed, the key is on",
        "recipient_asked": f"{by} asked to add {data.get('label', '')}",
        "recipient_confirmed": f"{by} confirmed the new recipient",
        "fee_paid": f"Fee of {zec(data.get('zat', 0))} seen on the chain",
        "clock_moved": f"Demo clock moved by {data.get('hours', 0)} hours",
    }.get(event, event)


def outcome(decision: dict, network: dict[str, dict]) -> tuple[str, str] | None:
    """What became of the payment in the vault, apart from what ThirdKey decided."""
    seen = network.get(decision["proposal_id"])
    if not seen:
        return None
    if seen["status"] == "Broadcast":
        return "paid", "Paid by the two people" if decision["verdict"] == "refused" else "Paid"
    if seen["status"] in ("Open", "Approved"):
        both = seen["signatures"] >= 2
        return "open", "Both signatures are in, sending" if both else f"Waiting, {seen['signatures']} of 2 signatures"
    return "closed", "Closed, no money moved"


def replay(demo: Demo, decisions: list[dict]) -> dict:
    """Turn the scenario's output into steps, the state of the three keys and a result."""
    reasons = {d["proposal_id"]: d["reasons"] for d in decisions}
    keys = {"director": "", "accountant": "", "thirdkey": ""}
    steps, paid, blocked = [], 0, 0
    for kind, text in list(demo.lines):
        if kind == "do":
            keys = dict.fromkeys(keys, "")
        elif kind == "wait" and text.startswith("ThirdKey"):
            keys["thirdkey"] = "busy"
        elif kind == "refused":
            keys["thirdkey"] = "no"
            text = ". ".join(["ThirdKey refused", *reasons.get(text, [])])
        elif kind == "ok" and "signed" in text:
            keys["thirdkey" if text.startswith("ThirdKey") else text.split("'")[0].lower()] = "yes"
        paid += kind == "paid"
        blocked += kind == "blocked"
        steps.append((kind, text))
    return {"title": demo.title, "running": demo.running, "steps": steps, "keys": keys,
            "paid": paid, "blocked": blocked, "failed": any(k == "fail" for k, _ in steps)}


def create_app(store: Store, service: Service, codes: dict[str, str], poll_seconds: float = 0,
               demo: Demo | None = None) -> FastAPI:
    sessions: dict[str, str] = {}
    live: dict = {"ok": None, "balance": None}

    async def watch():
        while True:
            try:
                live["balance"] = await asyncio.to_thread(service.signer.balance)
            except SignerError as e:
                log.warning("balance: %s", e)
            try:
                await service.tick()
                live["ok"] = True
            except Exception:
                log.exception("could not read proposals")
                live["ok"] = False
            await asyncio.sleep(poll_seconds)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        task = asyncio.create_task(watch()) if poll_seconds else None
        yield
        if task:
            task.cancel()

    app = FastAPI(title="ThirdKey", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    # Another website must not reach the panel through a name that points to this computer.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=HOSTS)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["zec"] = zec
    # A new version of the styles must not be hidden by the browser's cache.
    templates.env.globals["version"] = max(int(f.stat().st_mtime) for f in (HERE / "static").iterdir())
    templates.env.filters["when"] = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%d %b, %H:%M UTC")
    templates.env.filters["short"] = lambda a: a if len(a) < 24 else f"{a[:12]}…{a[-8:]}"
    pages = {k: v for k, v in PAGES.items() if demo or k != "demo"}

    def who(request: Request) -> str | None:
        return sessions.get(request.cookies.get(COOKIE, ""))

    def current(request: Request) -> str:
        """The panel page a form was sent from, or the one named in a link like /login?rules."""
        came = urlsplit(request.headers.get("referer", ""))
        page = came.query if came.path == "/login" else came.path.removeprefix("/app/")
        return page if page in pages else "overview"

    def back(request: Request) -> RedirectResponse:
        return RedirectResponse(f"/app/{current(request)}", 303)

    def show(request: Request, page: str, error: str = "", status: int = 200) -> HTMLResponse:
        part = request.headers.get("x-part") == "1"
        data = store.snapshot()
        network = getattr(service.signer, "network", {})
        for d in data["decisions"]:
            d["outcome"] = outcome(d, network)
            d["txid"] = (network.get(d["proposal_id"]) or {}).get("txid")
        return templates.TemplateResponse(request, "live.html" if part else "app.html", {
            **data, "me": who(request), "page": page, "pages": pages, "error": error,
            "limits": store.limits, "fee": store.fee, "cooldown_hours": round(store.cooldown / 3600),
            "signer_ok": live["ok"], "balance": live["balance"], "ai_on": service.infer is not None,
            "audit_ok": store.audit_intact(), "now": store.now(),
            "days_ahead": round((store.now() - time.time()) / 86_400),
            "known": {r["address"]: r for r in data["recipients"]},
            "asked": {r["address"] for r in data["requests"]}, "filter": request.query_params.get("show", ""),
            "log": [{**e, "text": sentence(e["event"], e["data"])} for e in store.audit()] if page == "log" else [],
            "demo": demo, "scenarios": SCENARIOS, "run": replay(demo, data["decisions"]) if demo else None,
        }, status_code=status)

    def act(request: Request, change) -> HTMLResponse | RedirectResponse:
        me = who(request)
        if not me:
            return RedirectResponse("/login", 303)
        try:
            change(me)
        except NotAllowed as e:
            return show(request, current(request), str(e), 400)
        return back(request)

    def sign_in(role: str, response: RedirectResponse) -> RedirectResponse:
        token = secrets.token_urlsafe(32)
        sessions[token] = role
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict", max_age=8 * 3600)
        return response

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        return templates.TemplateResponse(request, "landing.html", {
            "me": who(request), "demo": demo, "fee": store.fee})

    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request):
        return templates.TemplateResponse(request, "login.html", {"error": "", "demo": demo})

    @app.post("/login")
    async def login(request: Request, code: str = Form(...)):
        role = next((r for r, c in codes.items() if hmac.compare_digest(c.encode(), code.encode())), None)
        if not role:
            await asyncio.sleep(1)
            return templates.TemplateResponse(
                request, "login.html", {"error": "This code is not valid.", "demo": demo}, status_code=403)
        return sign_in(role, back(request))

    @app.post("/logout")
    def logout(request: Request):
        sessions.pop(request.cookies.get(COOKIE, ""), None)
        return RedirectResponse("/", 303)

    @app.get("/app")
    def panel():
        return RedirectResponse("/app/overview", 303)

    @app.get("/app/{page}", response_class=HTMLResponse)
    def panel_page(request: Request, page: str):
        if not who(request):
            return HTMLResponse("", 401) if request.headers.get("x-part") else RedirectResponse("/login", 303)
        if page not in pages:
            return RedirectResponse("/app/overview", 303)
        return show(request, page)

    @app.post("/freeze")
    def freeze(request: Request):
        return act(request, store.freeze)

    @app.post("/unfreeze")
    def unfreeze(request: Request):
        return act(request, lambda me: store.ask("unfreeze", me))

    @app.post("/recipients")
    def add_recipient(request: Request, address: str = Form(...), label: str = Form(...)):
        return act(request, lambda me: store.ask("recipient", me, address.strip(), label.strip()[:60]))

    @app.post("/requests/{request_id}/confirm")
    def confirm(request: Request, request_id: int):
        return act(request, lambda me: store.confirm(request_id, me))

    if demo:
        def started(ok: bool) -> None:
            if not ok:
                raise NotAllowed("Wait until the current scenario ends")

        @app.post("/demo/enter/{role}")
        def enter(request: Request, role: str):
            """Demo vaults hold test money only, so a role needs no code here."""
            if role not in PEOPLE:
                return RedirectResponse("/login", 303)
            sessions.pop(request.cookies.get(COOKIE, ""), None)
            return sign_in(role, back(request))

        @app.post("/demo/run/{scenario}")
        def run(request: Request, scenario: str):
            return act(request, lambda me: started(demo.start(scenario)))

        @app.post("/demo/clock")
        def clock(request: Request):
            return act(request, lambda me: store.move_clock(86_400))

        @app.post("/demo/pay")
        def pay(request: Request, address: str = Form(...), amount: str = Form(...), memo: str = Form("")):
            def change(me: str) -> None:
                try:
                    zat = int(Decimal(amount.replace(",", ".")) * 100_000_000)
                except (InvalidOperation, ValueError, OverflowError):
                    raise NotAllowed("Write the amount as a number, for example 0.25")
                if not demo.valid(address.strip(), zat):
                    raise NotAllowed("Check the address and the amount")
                started(demo.pay(address.strip(), zat, memo))
            return act(request, change)

    return app
