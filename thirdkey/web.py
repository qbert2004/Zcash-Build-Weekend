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

from thirdkey.analyst import REPORTS_PER_DAY
from thirdkey.demo import SCENARIOS, Demo
from thirdkey.letters import LETTERS_PER_DAY, LEVELS, SIGNS, advice, samples
from thirdkey.masking import MAX_TEXT
from thirdkey.policy import zec
from thirdkey.service import Service
from thirdkey.studio import mount_studio
from thirdkey.signer import SignerError
from thirdkey.store import MIN_PASSWORD, PEOPLE, NotAllowed, Store

log = logging.getLogger(__name__)
HERE = Path(__file__).resolve().parent
COOKIE = "thirdkey_session"
PAGES = {"overview": "Overview", "letters": "Check a letter", "pay": "New payment", "payments": "Payments", "recipients": "Recipients",
         "analysis": "AI analysis", "rules": "Rules and fee", "log": "Activity log", "demo": "Attack lab"}
HOSTS = ["127.0.0.1", "localhost", "testserver"]
SESSION_SECONDS = 8 * 3600
HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; "
                               "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}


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
        "recipient_declined": f"{by} declined to add {data.get('label', '')}",
        "recipient_removed": f"{by} removed {data.get('label', '')}",
        "unfreeze_declined": f"{by} declined to turn the key on",
        "fee_paid": f"Fee of {zec(data.get('zat', 0))} seen on the chain",
        "local_report": "Local rules generated a payment report",
        "local_letter": "Local rules checked the letter",
        "analysed": f"AI read the payments and found {data.get('findings', 0)} strange "
                    f"{'thing' if data.get('findings') == 1 else 'things'}",
        "letter_checked": f"{by} checked a letter: {LEVELS.get(data.get('level'), '')}",
        "letter_read": f"AI read the letter: {LEVELS.get(data.get('level'), '')}",
        "password_created": f"{by} created a password",
        "signed_in": f"{by} signed in",
        "policy_proposed": f"{by} proposed policy #{data.get('id')}",
        "policy_approved": f"{by} activated policy #{data.get('id')}",
        "policy_rejected": f"{by} cancelled policy request #{data.get('id')}",
        "policy_pause": "Consecutive refusals paused the key",
        "clock_moved": f"Demo clock moved by {data.get('hours', 0)} hours",
    }.get(event, event)


def stuck(decision: dict, seen: dict, now: float) -> bool:
    """Both people signed, but the payment never left. Sending takes seconds, so after two minutes it will not."""
    return seen["status"] == "Approved" and seen["signatures"] >= 2 and now - decision["at"] > 120


def outcome(decision: dict, network: dict[str, dict], now: float = 0) -> tuple[str, str] | None:
    """What became of the payment in the vault, apart from what ThirdKey decided."""
    seen = network.get(decision["proposal_id"])
    if not seen:
        return None
    if seen["status"] == "Broadcast" and not seen.get("block"):
        return "open", "Sent, not in a block yet"
    if seen["status"] == "Broadcast":
        return "paid", "Paid by the two people" if decision["verdict"] == "refused" else "Paid"
    if seen["status"] in ("Open", "Approved"):
        if stuck(decision, seen, now):
            return "due", "Signed, but never sent"
        both = seen["signatures"] >= 2
        return "open", "Both signatures are in, sending" if both else f"Waiting, {seen['signatures']} of 2 signatures"
    return "closed", "Closed, no money moved"


def votes_of(seen: dict, demo: Demo) -> dict[str, str]:
    return {who: "yes" if member in seen["approved"] else "no" if member in seen["declined"] else ""
            for who, member in demo.members.items()}


def still_open(decisions: list[dict], network: dict[str, dict], demo: Demo, now: float = 0) -> list[dict]:
    """Payments that the two people can still approve together, or must cancel because they hold money."""
    found = []
    for d in decisions:
        seen = network.get(d["proposal_id"])
        if not seen or seen["status"] not in ("Open", "Approved") or d["proposal_id"] in demo.closed:
            continue
        left = stuck(d, seen, now) and not demo.running
        if not left and (seen["signatures"] >= 2 or d["verdict"] == "signed"
                         or (d["verdict"] == "reserved" and demo.running)):
            continue
        votes = votes_of(seen, demo)
        author = next((who for who, member in demo.members.items() if member == seen["author"]), "")
        found.append({**d, "votes": votes, "author": author, "stuck": left})
    return found


def replay(demo: Demo, decisions: list[dict]) -> dict:
    """Turn the scenario's output into steps, the state of the three keys and a result."""
    reasons = {d["proposal_id"]: d["reasons"] for d in decisions}
    keys = {"director": "", "accountant": "", "thirdkey": ""}
    steps, paid, blocked, waiting = [], 0, 0, ""
    for kind, text in list(demo.lines):
        if kind == "do":
            keys = dict.fromkeys(keys, "")
        elif kind == "wait" and text.startswith("ThirdKey"):
            keys["thirdkey"] = "busy"
        elif kind == "refused":
            keys["thirdkey"] = "no"
            text = ". ".join(["ThirdKey refused", *reasons.get(text, [])])
        elif kind == "open":
            waiting, text = text, f"One signature is not enough. The {text} can still approve it"
        elif kind == "ok" and "signed" in text:
            keys["thirdkey" if text.startswith("ThirdKey") else text.split("'")[0].lower()] = "yes"
        paid += kind == "paid"
        blocked += kind == "blocked"
        steps.append((kind, text))
    return {"title": demo.title, "running": demo.running, "steps": steps, "keys": keys,
            "manual": demo.manual, "waiting": waiting, "paid": paid, "blocked": blocked, "failed": any(k == "fail" for k, _ in steps)}


def cookie(request: Request) -> str:
    """Browsers send a cookie to every port of a computer, so two vaults side by side need different names."""
    return f"{COOKIE}_{request.url.port or 80}"


def create_app(store: Store, service: Service, codes: dict[str, str], poll_seconds: float = 0,
               demo: Demo | None = None, *, policy_infer=None) -> FastAPI:
    sessions: dict[str, tuple[str, float]] = {}
    guess = asyncio.Lock()
    jobs: set[asyncio.Task] = set()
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

    async def analyst():
        """Apart from watch(), because a slow AI must not hold up the signing."""
        while True:
            try:
                if service.analysis_due():
                    await service.analyse("thirdkey")
            except Exception:
                log.exception("could not write a report")
            await asyncio.sleep(poll_seconds)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        tasks = [asyncio.create_task(job()) for job in (watch, analyst)] if poll_seconds else []
        yield
        for task in tasks:
            task.cancel()

    app = FastAPI(title="ThirdKey", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    # Another website must not reach the panel through a name that points to this computer.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=HOSTS)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # Browsers treat every port of this computer as one site, so the cookie alone proves nothing.
        origin = request.headers.get("origin")
        if request.method == "POST" and origin is not None and (
                urlsplit(origin).netloc != request.headers.get("host")):
            return HTMLResponse("This request came from another site.", 403, HEADERS)
        response = await call_next(request)
        response.headers.update(HEADERS)
        if not request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals["simulated"] = getattr(demo, "simulated", False)
    templates.env.filters["zec"] = zec
    templates.env.globals.update(signs=SIGNS, levels=LEVELS, advice=advice)
    # A new version of the styles must not be hidden by the browser's cache.
    templates.env.globals["version"] = max(int(f.stat().st_mtime) for f in (HERE / "static").iterdir())
    templates.env.filters["when"] = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%d %b, %H:%M UTC")
    templates.env.filters["short"] = lambda a: a if len(a) < 24 else f"{a[:12]}…{a[-8:]}"
    pages = {k: v for k, v in PAGES.items() if (k != "pay" or demo) and (k != "demo" or (demo and demo.lab))}

    def who(request: Request) -> str | None:
        role, until = sessions.get(request.cookies.get(cookie(request), ""), (None, 0.0))
        return role if time.monotonic() < until else None

    def current(request: Request) -> str:
        """The panel page a form was sent from, or the one named in a link like /login?rules."""
        came = urlsplit(request.headers.get("referer", ""))
        page = came.query if came.path in ("/login", "/start") else came.path.removeprefix("/app/")
        return page if page in pages else "overview"

    def back(request: Request) -> RedirectResponse:
        return RedirectResponse(f"/app/{current(request)}", 303)

    def second_tab(request: Request) -> str:
        """One browser keeps one sign-in per host name, and this computer has two names."""
        host = {"127.0.0.1": "localhost", "localhost": "127.0.0.1"}.get(request.url.hostname or "")
        return f"http://{host}:{request.url.port or 80}/app/pay" if host else ""

    def show(request: Request, page: str, error: str = "", status: int = 200) -> HTMLResponse:
        part = request.headers.get("x-part") == "1"
        data = store.snapshot()
        if getattr(demo, "simulated", False):
            live["balance"] = demo.balance()
        network = getattr(service.signer, "network", {})
        for d in data["decisions"]:
            d["outcome"] = outcome(d, network, 0 if demo and demo.running else store.now())
            seen = network.get(d["proposal_id"]) or {}
            d["txid"] = seen.get("txid")
            d["votes"] = votes_of(seen, demo) if demo and "approved" in seen else {}
        by_id = {d["proposal_id"]: d for d in data["decisions"]}
        report = store.last_report()
        findings = [{**f, "payments": [by_id[i] for i in f["ids"] if i in by_id]}
                    for f in (report or {}).get("findings", [])]
        waiting = still_open(data["decisions"], network, demo, store.now()) if demo else []
        for d in waiting:
            d["hints"] = [f for f in findings if d["proposal_id"] in f["ids"]]
        warnings = store.letter_warnings()
        for r in data["requests"]:
            r["letter"] = warnings.get(r["address"])
        for d in waiting:
            d["letter"] = next((warnings[p["address"]] for p in d["payments"] if p["address"] in warnings), None)
        ready = samples(demo.shop, demo.stranger) if demo and demo.shop and demo.stranger else {}
        facts = [{**f, "payments": [by_id[i] for i in f["ids"] if i in by_id]}
                 for f in service.facts()] if page == "analysis" else []
        return templates.TemplateResponse(request, "live.html" if part else "app.html", {
            **data, "report": report, "findings": findings, "facts": facts,
            "analysing": service.analysing, "analyst_on": service.can_analyse, "local_checks": service.local_checks, "me": who(request), "page": page, "pages": pages, "error": error,
            "limits": store.limits, "fee": store.fee, "cooldown_hours": round(store.cooldown / 3600),
            "missing_model": service.missing_model,
            "signer_ok": live["ok"], "balance": live["balance"], "ai_on": service.infer is not None,
            "audit_ok": store.audit_intact(), "now": store.now(),
            "days_ahead": round((store.now() - time.time()) / 86_400),
            "known": {r["address"]: r for r in data["recipients"]},
            "asked": {r["address"] for r in data["requests"]}, "filter": request.query_params.get("show", ""),
            "log": [{**e, "text": sentence(e["event"], e["data"])} for e in store.audit()] if page == "log" else [],
            "other": {"director": "accountant", "accountant": "director"}.get(who(request), ""),
            "has_password": [p for p in PEOPLE if store.has_password(p)], "second_tab": second_tab(request),
            "demo": demo, "scenarios": SCENARIOS, "run": replay(demo, data["decisions"]) if demo else None,
            "open": waiting, "letter": service.letters.get(who(request)), "samples": ready,
            "draft": ready.get(request.query_params.get("example", ""), ("", ""))[1],
        }, status_code=status)

    def act(request: Request, change, to: str = "") -> HTMLResponse | RedirectResponse:
        me = who(request)
        if not me:
            return RedirectResponse("/login", 303)
        try:
            change(me)
        except NotAllowed as e:
            return show(request, current(request), str(e), 400)
        return RedirectResponse(f"/app/{to}", 303) if to else back(request)

    def door(request: Request, error: str = "", person: str = "", new: bool = False, status: int = 200) -> HTMLResponse:
        return templates.TemplateResponse(request, "login.html", {
            "error": error, "demo": demo, "new": new, "person": person, "people": PEOPLE, "shortest": MIN_PASSWORD,
            "has_password": [p for p in PEOPLE if store.has_password(p)]}, status_code=status)

    def sign_in(request: Request, role: str) -> RedirectResponse:
        previews.pop(request.cookies.get(cookie(request), ""), None)
        sessions.pop(request.cookies.get(cookie(request), ""), None)
        response, now = back(request), time.monotonic()
        for old in [t for t, (_, until) in sessions.items() if until <= now]:
            previews.pop(old, None)
            del sessions[old]
        token = secrets.token_urlsafe(32)
        sessions[token] = role, now + SESSION_SECONDS
        response.set_cookie(cookie(request), token, httponly=True, samesite="strict", max_age=SESSION_SECONDS)
        return response

    @app.get("/", response_class=HTMLResponse)
    def home(request: Request):
        return templates.TemplateResponse(request, "landing.html", {
            "me": who(request), "demo": demo, "fee": store.fee})

    @app.get("/login", response_class=HTMLResponse)
    def login_page(request: Request):
        return door(request)

    @app.post("/login")
    async def login(request: Request, person: str = Form(""), password: str = Form("")):
        if person in PEOPLE and not store.has_password(person):
            return door(request, f"The {person} has no password yet. Create it first.", person, new=True, status=403)
        async with guess:  # one guess at a time, so sending many at once does not help
            ok = person in PEOPLE and await asyncio.to_thread(store.sign_in, person, password)
            if not ok:
                await asyncio.sleep(1)
        return sign_in(request, person) if ok else door(request, "Wrong person or password.", person, status=403)

    @app.get("/start", response_class=HTMLResponse)
    def start_page(request: Request):
        return door(request, new=True)

    @app.post("/start")
    async def start(request: Request, person: str = Form(""), password: str = Form(""), again: str = Form(""),
                    code: str = Form("")):
        """The first visit. The code from the settings works only until the person has a password."""
        if person not in PEOPLE:
            return door(request, "Choose who you are.", new=True, status=400)
        if not demo:
            async with guess:
                ok = hmac.compare_digest(codes[person].encode(), code.encode())
                if not ok:
                    await asyncio.sleep(1)
            if not ok:
                return door(request, "This first code is not valid.", person, new=True, status=403)
        if password != again:
            return door(request, "The two passwords are not the same.", person, new=True, status=400)
        try:
            await asyncio.to_thread(store.create_password, person, password)
        except NotAllowed as e:
            return door(request, str(e), person, new=not store.has_password(person), status=400)
        for old in [t for t, (role, _) in sessions.items() if role == person]:
            previews.pop(old, None)
            del sessions[old]  # whoever was in without a password is out
        return sign_in(request, person)

    @app.post("/logout")
    def logout(request: Request):
        previews.pop(request.cookies.get(cookie(request), ""), None)
        sessions.pop(request.cookies.get(cookie(request), ""), None)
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
        def change(me: str) -> None:
            if demo and (problem := demo.wrong_network(address.strip())):
                raise NotAllowed(problem)
            store.ask("recipient", me, address.strip(), label.strip()[:60])
        return act(request, change)

    @app.post("/recipients/remove")
    def remove_recipient(request: Request, address: str = Form(...)):
        return act(request, lambda me: store.remove(address, me))

    @app.post("/requests/{request_id}/decline")
    def decline(request: Request, request_id: int):
        return act(request, lambda me: store.decline(request_id, me))

    @app.post("/requests/{request_id}/confirm")
    def confirm(request: Request, request_id: int):
        return act(request, lambda me: store.confirm(request_id, me))

    def letter_of(me: str) -> dict:
        if me not in service.letters:
            raise NotAllowed("Paste a letter first")
        return service.letters[me]

    @app.post("/letters")
    def check_letter(request: Request, text: str = Form("")):
        def change(me: str) -> None:
            if not text.strip():
                raise NotAllowed("Paste a letter first")
            if len(text) > MAX_TEXT:
                raise NotAllowed(f"The letter is too long, the limit is {MAX_TEXT} characters")
            service.check_letter(me, text)
        return act(request, change, to="letters")

    @app.post("/letters/hide")
    def hide_words(request: Request, words: str = Form("")):
        def change(me: str) -> None:
            if letter_of(me)["ai"] in ("reading", "done"):
                raise NotAllowed("AI has already got this letter. Check it again to hide more")
            service.hide_words(me, tuple(w.strip() for w in words[:500].split(",") if w.strip()))
        return act(request, change, to="letters")

    @app.post("/letters/read")
    async def read_letter(request: Request):
        def change(me: str) -> None:
            if not service.can_analyse:
                raise NotAllowed("AI is switched off in the settings")
            letter_of(me)
            if store.letters_today() >= LETTERS_PER_DAY:
                raise NotAllowed(f"AI has already read {LETTERS_PER_DAY} letters in 24 hours")
            jobs.add(job := asyncio.create_task(service.read_letter(me)))
            job.add_done_callback(jobs.discard)
        response = act(request, change, to="letters")
        await asyncio.sleep(0)  # let the job start, so the page already shows that AI is reading
        return response

    @app.post("/letters/forget")
    def forget_letter(request: Request):
        return act(request, lambda me: service.letters.pop(me, None), to="letters")

    @app.post("/analysis")
    async def analyse(request: Request):
        def change(me: str) -> None:
            if not service.can_analyse:
                raise NotAllowed("AI is switched off in the settings")
            if service.analysing:
                return  # a second press while it reads is not a mistake
            if store.reports_today() >= REPORTS_PER_DAY:
                raise NotAllowed(f"AI has already written {REPORTS_PER_DAY} reports in 24 hours")
            jobs.add(job := asyncio.create_task(service.analyse(me)))
            job.add_done_callback(jobs.discard)
        return act(request, change)

    if demo:
        def started(ok: bool) -> None:
            if not ok:
                raise NotAllowed("Wait until the current scenario ends")

        @app.post("/demo/enter/{role}")
        def enter(request: Request, role: str):
            """Demo vaults hold test money only, so a person without a password can be played by anyone."""
            if role not in PEOPLE or store.has_password(role):
                return RedirectResponse("/login", 303)
            return sign_in(request, role)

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
                if problem := demo.wrong_network(address.strip()):
                    raise NotAllowed(problem)
                if live["balance"] and zat > live["balance"]["total_zat"]:
                    raise NotAllowed(f"The vault has only {zec(live['balance']['total_zat'])}")
                started(demo.create(me, address.strip(), zat, memo))
            return act(request, change, to="pay")

        @app.post("/demo/payments/{proposal_id}/{word}")
        def answer(request: Request, proposal_id: str, word: str):
            def change(me: str) -> None:
                network = getattr(service.signer, "network", {})
                d = next((d for d in still_open(store.snapshot()["decisions"], network, demo, store.now())
                          if d["proposal_id"] == proposal_id), None)
                if not d or word not in ("approve", "decline"):
                    raise NotAllowed("This payment is no longer open")
                if d["stuck"] and (word == "approve" or d["author"] != me):
                    raise NotAllowed(f"Only the {d['author'] or 'person who created it'} can cancel this payment")
                if word == "approve" and d["votes"].get(me) == "yes":
                    raise NotAllowed("You have already signed this payment. The other person must approve it")
                started(demo.answer(me, proposal_id, "cancel" if word == "decline" and d["author"] == me else word))
            return act(request, change, to="pay")  # the page that shows the keys at work

    previews = mount_studio(app, templates, store, who, cookie, policy_infer, pages, demo, service.private)
    return app
