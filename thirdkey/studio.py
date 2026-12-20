"""Policy Studio. Temporary previews are bound to a signed-in browser session."""
import secrets
from dataclasses import dataclass

from fastapi import Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from thirdkey.architect import PROFILE, architect_query, explain, manual_rules, parse_architecture
from thirdkey.policy_ai import Query, audit_query, compile_query, parse_response
from thirdkey.rules import RULE_GROUPS, describe
from thirdkey.store import NotAllowed


@dataclass
class Preview:
    version: int
    token: str
    query: Query | None = None
    candidate: dict | None = None
    reasons: dict | None = None


def mount_studio(app, templates, store, who, cookie, infer, pages, demo, private):
    previews: dict[str, Preview] = {}

    def role(request, *, director=False):
        me = who(request)
        if not me or (director and me != "director"):
            raise HTTPException(403, "Sign in with the required role.")
        return me

    def page(request, *, error="", **data):
        version, active, pending = store.policies()
        groups = {name: describe({k: active[k] for k in keys})[0]
                  for name, keys in RULE_GROUPS.items() if name in active}
        return templates.TemplateResponse(request, "studio.html", {
            "me": role(request), "error": error, "policy_version": version, "pages": pages, "page": "policies",
            "demo": demo, "has_password": [p for p in ("director", "accountant") if store.has_password(p)], "active": active,
            "groups": groups, "profile": PROFILE, "explain": explain,
            "pending_reasons": store.policy_reasons(pending["id"]) if pending else {},
            "active_reasons": store.policy_reasons(version) if version else {},
            "pending": pending, "describe": describe, "enabled": infer is not None, **data,
        }, status_code=400 if error else 200, headers={"Cache-Control": "no-store"})

    def consume(request, token):
        role(request, director=True)
        session = request.cookies[cookie(request)]
        item = previews.get(session)
        if not item or not secrets.compare_digest(item.token.encode(), token.encode()):
            raise HTTPException(409, "Expired preview. Start again.")
        del previews[session]
        if store.policies()[0] != item.version:
            raise HTTPException(409, "Policy changed. Start again.")
        return item

    @app.get("/policies")
    def studio(request: Request):
        role(request)
        return page(request)

    @app.post("/policies/architect")
    def architect(request: Request, tags: list[str] = Form([]), language: str = Form("English")):
        role(request, director=True)
        if infer is None:
            raise HTTPException(403)
        version, _, pending = store.policies()
        if pending:
            return page(request, error="Resolve the pending policy first.")
        try:
            query = architect_query(tags, language)
        except ValueError as exc:
            return page(request, error=str(exc))
        item = Preview(version, secrets.token_urlsafe(), query=query)
        previews[request.cookies[cookie(request)]] = item
        return page(request, preview=item, tags=tags, language=language)

    @app.post("/policies/manual")
    async def manual(request: Request, version: int = Form()):
        role(request, director=True)
        current, active, pending = store.policies()
        if pending or current != version:
            return page(request, error="Policy changed. Review the latest version first.")
        try:
            candidate = manual_rules(await request.form(), active)
        except (TypeError, ValueError, OverflowError):
            return page(request, error="Check ranges and paired fields. Night hours must differ. Nothing changed.", manual=True)
        if candidate == active:
            return page(request, error="No changes to review.", manual=True)
        draft = Preview(version, secrets.token_urlsafe(), candidate=candidate)
        previews[request.cookies[cookie(request)]] = draft
        return page(request, draft=draft, manual=True)

    @app.post("/policies/preview")
    def preview(request: Request, action: str = Form(), instructions: str = Form("")):
        role(request, director=True)
        version, rules, _ = store.policies()
        if action not in ("compile", "audit") or infer is None:
            raise HTTPException(403)
        if action == "compile" and any(w.casefold() in instructions.casefold() for w in private):
            return page(request, error="Private terms blocked. Nothing sent.")
        try:
            query = audit_query(store.limits, rules) if action == "audit" else compile_query(instructions)
        except ValueError as exc:
            return page(request, error=str(exc), instructions=instructions)
        item = Preview(version, secrets.token_urlsafe(), query=query)
        previews[request.cookies[cookie(request)]] = item
        return page(request, preview=item, instructions=instructions)

    @app.post("/policies/run")
    async def run(request: Request, token: str = Form()):
        item = consume(request, token)
        if item.query is None or infer is None:
            raise HTTPException(409)
        try:
            result = await infer(item.query.prompt)
            if result.get("error"):
                raise ValueError()
            active = store.policies()[1]
            reasons = None
            if item.query.architect:
                reasons, candidate = parse_architecture(result["description"], active)
                notes = [] if candidate else ["The recommendations already match your policy."]
            else:
                notes, candidate = parse_response(item.query, result["description"], active)
        except Exception:
            return page(request, error="Overpay unavailable or invalid reply. No changes. Check the rules and retry.")
        if store.policies()[0] != item.version:
            return page(request, error="Policy changed while waiting. Please start again.")
        draft = Preview(item.version, secrets.token_urlsafe(), candidate=candidate, reasons=reasons)
        if candidate is not None:
            previews[request.cookies[cookie(request)]] = draft
        return page(request, notes=notes, draft=draft, audited=item.query.audit, architect=item.query.architect)

    @app.post("/policies/remove")
    def remove(request: Request, version: int = Form(), rule: str = Form()):
        role(request, director=True)
        current, active, pending = store.policies()
        if pending or current != version or rule not in RULE_GROUPS or rule not in active:
            return page(request, error="Review the current policy and resolve any pending request first.")
        candidate = {k: v for k, v in active.items() if k not in RULE_GROUPS[rule]}
        draft = Preview(current, secrets.token_urlsafe(), candidate=candidate)
        previews[request.cookies[cookie(request)]] = draft
        return page(request, draft=draft, removing=rule)

    @app.post("/policies/propose")
    def propose(request: Request, token: str = Form()):
        draft = consume(request, token)
        if draft.candidate is None:
            raise HTTPException(409)
        try:
            store.propose_policy("director", draft.version, draft.candidate, reasons=draft.reasons)
        except NotAllowed as exc:
            return page(request, error=str(exc))
        return RedirectResponse("/policies", 303)

    @app.post("/policies/{rid}/resolve")
    def resolve(request: Request, rid: int, action: str = Form()):
        me = role(request)
        if action not in ("confirm", "reject"):
            raise HTTPException(400)
        try:
            store.resolve_policy(me, rid, action == "confirm")
        except NotAllowed as exc:
            return page(request, error=str(exc))
        return RedirectResponse("/policies", 303)

    return previews
