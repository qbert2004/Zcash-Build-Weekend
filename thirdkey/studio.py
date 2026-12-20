"""Policy Studio. Temporary previews are bound to a signed-in browser session."""
import secrets
from dataclasses import dataclass

from fastapi import Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from thirdkey.policy_ai import Query, audit_query, compile_query, parse_response
from thirdkey.rules import RULE_GROUPS, describe
from thirdkey.store import NotAllowed


@dataclass
class Preview:
    version: int
    token: str
    query: Query | None = None
    candidate: dict | None = None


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
            "groups": groups,
            "pending": pending, "describe": describe, "enabled": infer is not None, **data,
        }, status_code=400 if error else 200, headers={"Cache-Control": "no-store"})

    def consume(request, token):
        role(request, director=True)
        session = request.cookies[cookie]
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
        previews[request.cookies[cookie]] = item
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
            notes, candidate = parse_response(item.query, result["description"], store.policies()[1])
        except Exception:
            return page(request, error="Overpay unavailable or invalid reply. No changes. Check the rules and retry.")
        if store.policies()[0] != item.version:
            return page(request, error="Policy changed while waiting. Please start again.")
        draft = Preview(item.version, secrets.token_urlsafe(), candidate=candidate)
        if candidate is not None:
            previews[request.cookies[cookie]] = draft
        return page(request, notes=notes, draft=draft, audited=item.query.audit)

    @app.post("/policies/remove")
    def remove(request: Request, version: int = Form(), rule: str = Form()):
        role(request, director=True)
        current, active, pending = store.policies()
        if pending or current != version or rule not in RULE_GROUPS or rule not in active:
            return page(request, error="Review the current policy and resolve any pending request first.")
        candidate = {k: v for k, v in active.items() if k not in RULE_GROUPS[rule]}
        draft = Preview(current, secrets.token_urlsafe(), candidate=candidate)
        previews[request.cookies[cookie]] = draft
        return page(request, draft=draft, removing=rule)

    @app.post("/policies/propose")
    def propose(request: Request, token: str = Form()):
        draft = consume(request, token)
        if draft.candidate is None:
            raise HTTPException(409)
        try:
            store.propose_policy("director", draft.version, draft.candidate)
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
