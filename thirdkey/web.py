"""Control panel for the two people who hold the other keys."""

from __future__ import annotations

import asyncio
import hmac
import logging
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from thirdkey.policy import zec
from thirdkey.service import Service
from thirdkey.studio import mount_studio
from thirdkey.store import NotAllowed, Store

log = logging.getLogger(__name__)
HERE = Path(__file__).resolve().parent
COOKIE = "thirdkey_session"


def create_app(store: Store, service: Service, codes: dict[str, str], poll_seconds: float = 0, *, infer=None) -> FastAPI:
    sessions: dict[str, str] = {}
    signer = {"ok": None}

    async def watch():
        while True:
            try:
                await service.tick()
                signer["ok"] = True
            except Exception:
                log.exception("could not read proposals")
                signer["ok"] = False
            await asyncio.sleep(poll_seconds)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        task = asyncio.create_task(watch()) if poll_seconds else None
        yield
        if task:
            task.cancel()

    app = FastAPI(title="ThirdKey", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.filters["zec"] = zec
    templates.env.filters["when"] = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%d %b %H:%M UTC")
    templates.env.filters["short"] = lambda a: a if len(a) < 24 else f"{a[:12]}…{a[-8:]}"

    def who(request: Request) -> str | None:
        return sessions.get(request.cookies.get(COOKIE, ""))

    def board(request: Request, name: str, error: str = "", status: int = 200):
        return templates.TemplateResponse(request, name, {
            "me": who(request), "error": error, "limits": store.limits, "signer_ok": signer["ok"],
            "ai_on": infer is not None, "fee": store.fee,
            "audit_ok": store.audit_intact(), "now": time.time(), **store.snapshot(),
        }, status_code=status)

    def act(request: Request, change) -> HTMLResponse | RedirectResponse:
        me = who(request)
        if not me:
            return RedirectResponse("/", 303)
        try:
            change(me)
        except NotAllowed as e:
            return board(request, "panel.html", str(e), 400)
        return RedirectResponse("/", 303)

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        if not who(request):
            return templates.TemplateResponse(request, "login.html", {"error": ""})
        return board(request, "panel.html")

    @app.get("/board", response_class=HTMLResponse)
    def live(request: Request):
        if not who(request):
            return HTMLResponse("", 401)
        return board(request, "board.html")

    @app.post("/login")
    async def login(request: Request, code: str = Form(...)):
        role = next((r for r, c in codes.items() if hmac.compare_digest(c.encode(), code.encode())), None)
        if not role:
            await asyncio.sleep(1)
            return templates.TemplateResponse(
                request, "login.html", {"error": "This code is not valid."}, status_code=403)
        token = secrets.token_urlsafe(32)
        sessions[token] = role
        response = RedirectResponse("/", 303)
        response.set_cookie(COOKIE, token, httponly=True, samesite="strict", max_age=8 * 3600)
        return response

    @app.post("/logout")
    def logout(request: Request):
        previews.pop(request.cookies.get(COOKIE, ""), None)
        sessions.pop(request.cookies.get(COOKIE, ""), None)
        return RedirectResponse("/", 303)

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

    previews = mount_studio(app, templates, store, who, COOKIE, infer)
    return app
