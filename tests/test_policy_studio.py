import asyncio
import json
import re
import time
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from tests.signin import sign_in
from thirdkey.policy import DAY, Limits, Payment, Proposal
from thirdkey.policy_ai import audit_query, compile_query, parse_response
from thirdkey.rules import validate
from thirdkey.service import Service
from thirdkey.store import NotAllowed, Store
from thirdkey.web import create_app

CODES = {"director": "director-code-1", "accountant": "accountant-code-2"}
LIMITS = Limits(100, 150, 500, 150, 10)
SAT = datetime(2026, 12, 19, tzinfo=timezone.utc).timestamp()


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "test.sqlite", LIMITS, cooldown=0)
    s.confirm(s.ask("recipient", "director", "u1secretaddress", "private-label"), "accountant", now=SAT)
    return s


def pay(pid, amount=40, memo=""):
    return Proposal(pid, "secret-author", (Payment("u1secretaddress", amount, memo),))


def activate(s, rules):
    rid = s.propose_policy("director", s.policies()[0], rules)
    s.resolve_policy("accountant", rid, True)


def token(response):
    assert response.status_code == 200, response.text
    return re.search('name="token" value="([^"]+)"', response.text)[1]


def test_private_end_to_end(store):
    store.decide(pay("private-id", 5, "secret-memo"), now=SAT)
    calls = []

    async def infer(prompt):
        calls.append(prompt)
        reply = ({"rules": {"require_memo": True}, "questions": [], "unsupported": []}
                 if len(calls) == 1 else {"findings": ["<script>test</script>"],
                                         "suggested_patch": {"weekend_limit_multiplier": 0.5}})
        return {"description": json.dumps(reply)}

    app = create_app(store, Service(store, None, None), CODES, policy_infer=infer)
    d, a = TestClient(app), TestClient(app)
    assert a.get("/policies").status_code == 403
    for client, name in ((d, "director"), (a, "accountant")):
        sign_in(client, name, CODES[name])
    data = {"action": "compile", "instructions": "Require memo"}
    assert a.post("/policies/preview", data=data).status_code == 403
    assert d.post("/policies/preview", data=dict(data, instructions="secret-memo")).status_code == 400
    preview = d.post("/policies/preview", data=data)
    assert not calls
    assert token(preview)
    result = d.post("/policies/run", data={"token": token(preview)})
    assert d.post("/policies/run", data={"token": token(preview)}).status_code == 409
    assert not store.check(pay("x"), now=SAT)
    draft = token(result)
    assert d.post("/policies/propose", data={"token": draft, "rules": "{}"}).status_code == 200
    assert not store.check(pay("x"), now=SAT)
    assert d.post("/policies/1/resolve", data={"action": "confirm"}).status_code == 400
    assert "Memo required" in a.get("/policies").text
    assert a.post("/policies/1/resolve", data={"action": "confirm"}).status_code == 200
    assert store.check(pay("x"), now=SAT) == ["Memo required on every output"]
    assert Store(store.path, LIMITS).policies()[:2] == (1, {"require_memo": True})
    preview = d.post("/policies/preview", data={"action": "audit", "instructions": "secret-memo"})
    result = d.post("/policies/run", data={"token": token(preview)})
    assert "&lt;script&gt;test" in result.text
    assert len(calls) == 2
    assert calls == [compile_query("Require memo").prompt, audit_query(LIMITS, {"require_memo": True}).prompt]
    assert all("secret" not in p and "private-" not in p for p in calls)
    d.post("/policies/propose", data={"token": token(result)})
    assert store.policies()[2]["rules"] == {"require_memo": True, "weekend_limit_multiplier": 0.5}
    a.post("/policies/2/resolve", data={"action": "reject"})
    assert store.policies() == (1, {"require_memo": True}, None)
    assert store.audit_intact()


def test_roles_and_stale_version(store):
    rules = {"require_memo": True}
    with pytest.raises(NotAllowed):
        store.propose_policy("accountant", 0, rules)
    rid = store.propose_policy("director", 0, rules)
    with pytest.raises(NotAllowed):
        store.propose_policy("director", 0, rules)
    store.resolve_policy("accountant", rid, True)
    with pytest.raises(NotAllowed):
        store.resolve_policy("accountant", rid, True)
    with pytest.raises(NotAllowed):
        store.propose_policy("director", 0, {"require_memo": False})


def test_compile():
    q = compile_query("Одному поставщику не больше 1 раза в сутки. После 2 отказов подряд пауза на 6 часов. "
                      "Ночью с 22 до 6 UTC лимит вдвое ниже.")
    assert "22" not in q.prompt and q.numbers == (1, 2, 6, 22, 6)
    reply = {"rules": {"max_payments_per_payee_24h": "N1", "cooloff_after_refusals": "N2",
                       "cooloff_hours": "N3", "night_hours_utc": ["N4", "N5"], "night_limit_multiplier": 0.5},
             "questions": [], "unsupported": []}
    _, rules = parse_response(q, json.dumps(reply), {})
    assert rules["night_hours_utc"] == [22, 6] and rules["cooloff_hours"] == 6
    reply["questions"] = ["Which timezone?"]
    assert parse_response(q, json.dumps(reply), {})[1] is None
    q = compile_query("On weekends reduce limit by 37%")
    assert "37" not in q.prompt
    assert parse_response(q, '{"rules":{"weekend_limit_multiplier":"reduce:N1"},"questions":[],"unsupported":[]}', {})[1] == {
        "weekend_limit_multiplier": 0.63}


@pytest.mark.parametrize("text", ["u1abcdef123456", "send 5 ZEC", "memo 0.45", "name@example.com", "123456789"])
def test_private_text_blocked(text):
    with pytest.raises(ValueError):
        compile_query(text)


@pytest.mark.parametrize("rules", [{"require_memo": 1}, {"cooloff_hours": 2}, {"unknown": 1},
                                   {"max_payments_per_payee_24h": True}, {"new_recipient_days": 5},
                                   {"night_hours_utc": [1, 1], "night_limit_multiplier": 0.5},
                                   {"weekend_limit_multiplier": 5}, {"weekend_limit_multiplier": float("nan")}])
def test_invalid(rules):
    with pytest.raises(ValueError):
        validate(rules)


def test_time_limits(store):
    activate(store, {"night_hours_utc": [22, 6], "night_limit_multiplier": 0.5,
                     "weekend_limit_multiplier": 0.75})
    assert store.check(pay("a", 51), SAT)
    assert not store.check(pay("a", 50), SAT)
    assert not store.check(pay("a", 75), SAT + 6 * 3600)
    assert store.check(pay("a", 76), SAT + 6 * 3600)
    assert store.check(pay("a", 51), SAT + 22 * 3600)
    assert not store.check(pay("a", 100), SAT + 2 * DAY + 12 * 3600)
    assert store.check(pay("a", 101), SAT + 2 * DAY + 12 * 3600)


def test_rolling_count_and_new_recipient(store):
    activate(store, {"max_payments_per_payee_24h": 1, "new_recipient_days": 2, "new_recipient_cap_pct": 20})
    payment = pay("x", 16).payments[0]
    assert store.check(Proposal("double", "x", (payment, payment)), SAT)
    assert store.decide(pay("a", 30), now=SAT) == "reserved"
    assert store.check(pay("b", 1), SAT + DAY - 1)
    assert not store.check(pay("b", 30), SAT + DAY)
    assert not store.check(pay("c", 40), SAT + 2 * DAY)


def test_pause_does_not_extend(store):
    activate(store, {"cooloff_after_refusals": 2, "cooloff_hours": 6})
    for pid in ("a", "b"):
        assert store.decide(pay(pid, 120), now=SAT) == "refused"
    assert store.decide(pay("c"), now=SAT + 1) == "refused"
    assert store.check(pay("d"), SAT + 21599)
    assert not store.check(pay("d"), SAT + 21600)


def test_payment_loop_is_local_and_rechecks_reservation(store, monkeypatch):
    monkeypatch.setattr(time, "time", lambda: SAT + 10)
    proposal = pay("retry")
    now = max(time.time(), SAT)
    assert store.decide(proposal, now=now) == "reserved"
    activate(store, {"require_memo": True})

    class Signer:
        def refill(self):
            pass

        def proposals(self):
            return [proposal, pay("new")], []

        def refuse(self, pid):
            assert pid == "new"

        def sign(self, pid):
            pytest.fail("New policy should block the reservation")

    asyncio.run(Service(store, Signer(), None).tick())
    assert store.verdict("new") == "refused"


@pytest.mark.parametrize("reply", [None, "invalid", '{"rules":{},"rules":{},"questions":[],"unsupported":[]}'])
def test_bad_provider_response(store, reply):
    async def infer(prompt):
        if reply is None:
            raise RuntimeError("private provider exception")
        return {"description": reply}

    d = TestClient(create_app(store, Service(store, None, None), CODES, policy_infer=infer))
    sign_in(d, "director", CODES["director"])
    preview = d.post("/policies/preview", data={"action": "compile", "instructions": "Require memo"})
    result = d.post("/policies/run", data={"token": token(preview)})
    assert result.status_code == 400 and "private provider exception" not in result.text
    assert store.policies() == (0, {}, None)


def test_compiler_exact_example_and_wire_payload(monkeypatch):
    import httpx
    from thirdkey.overpay_client import infer

    text = "Одному поставщику не больше 1 раза в сутки; если было 2 отказа подряд — стоп на 6 часов; ночью лимит вдвое ниже"
    q = compile_query(text)
    assert q.numbers == (1, 2, 6)
    answer = {"rules": {}, "questions": ["Which UTC hours?"], "unsupported": []}

    async def capture(self, url, *, headers, json):
        import json as codec
        assert url.endswith("/orders")
        assert set(json) == {"listing_id", "buyer_note", "pay"}
        assert codec.loads(json["buyer_note"]) == {"model": "fixture", "prompt": q.prompt}
        assert "N1" in q.prompt and "N2" in q.prompt and "N3" in q.prompt
        assert text not in q.prompt
        return httpx.Response(201, json={"id": "fixture", "delivered_content": {"description": codec.dumps(answer)}})

    monkeypatch.setattr(httpx.AsyncClient, "post", capture)
    result = asyncio.run(infer(q.prompt, model="fixture", token="fixture"))
    assert parse_response(q, result["description"], {}) == (["Which UTC hours?"], None)


def test_studio_examples():
    q = compile_query("Ограничь платежи одному поставщику до 3 раз в сутки. "
                      "После 4 отказов подряд заблокируй ключ на 12 часов.")
    assert q.numbers == (3, 4, 12)
    assert "заблокируй ключ на N3 часов" in q.prompt
    compile_query("Require memo. One payment per recipient per day. At night from 22 to 6 UTC halve the limit.")
    compile_query("Require memo. On weekends halve the limit. New recipients first 7 days maximum 20% of daily limit.")


def test_remove_requires_both_roles_without_ai(store):
    activate(store, {"require_memo": True, "night_hours_utc": [22, 6], "night_limit_multiplier": 0.5})
    app = create_app(store, Service(store, None, None), CODES)
    d, a = TestClient(app), TestClient(app)
    for client, name in ((d, "director"), (a, "accountant")):
        sign_in(client, name, CODES[name])
    assert "no longer pending" in d.post("/policies/1/resolve", data={"action": "reject"}).text
    data = {"rule": "night_hours_utc", "version": 1}
    assert a.post("/policies/remove", data=data).status_code == 403
    assert d.post("/policies/remove", data=dict(data, rule="daily_zat")).status_code == 400
    for rid in (2, 3):
        draft = d.post("/policies/remove", data=data)
        assert "Request removal" in draft.text and store.policies()[2] is None
        pending = d.post("/policies/propose", data={"token": token(draft)})
        assert "Remove after confirmation" in pending.text
        assert store.policies()[2]["rules"] == {"require_memo": True}
        assert store.check(pay("night", 60, "memo"), SAT)
        assert d.post(f"/policies/{rid}/resolve", data={"action": "confirm"}).status_code == 400
        if rid == 2:
            d.post("/policies/2/resolve", data={"action": "reject"})
            assert store.policies()[2] is None and store.policies()[0] == 1
    a.post("/policies/3/resolve", data={"action": "confirm"})
    assert not store.check(pay("night", 60, "memo"), SAT)
    assert store.check(pay("night", 60), SAT)
    assert d.post("/policies/remove", data=dict(data, rule="require_memo")).status_code == 400
    draft = d.post("/policies/remove", data={"version": 3, "rule": "require_memo"})
    d.post("/policies/propose", data={"token": token(draft)})
    assert store.check(pay("night", 60), SAT)
    a.post("/policies/4/resolve", data={"action": "confirm"})
    assert store.policies() == (4, {}, None)
    assert not store.check(pay("night", 60), SAT)
    assert store.check(pay("night", 101), SAT)
    assert store.audit_intact()


def test_live_studio_reads_key_only_on_server(tmp_path, monkeypatch):
    from scripts import studio_local

    monkeypatch.setattr(studio_local, "ROOT", tmp_path)
    calls = []

    async def capture(prompt, *, token):
        calls.append(token)
        return {"description": '{"rules":{"require_memo":true},"questions":[],"unsupported":[]}'}

    monkeypatch.setattr(studio_local, "infer", capture)
    d = TestClient(studio_local.local_app(), base_url="http://127.0.0.1:8010")
    sign_in(d, "director", "director-demo")
    assert "Set OVERPAY_TOKEN" in d.get("/policies").text
    (tmp_path / ".env").write_text("OVERPAY_TOKEN=temporary-example", encoding="utf8")
    preview = d.post("/policies/preview", data={"action": "compile", "instructions": "Require memo"})
    assert "Overpay key loaded" in preview.text and "temporary-example" not in preview.text and not calls
    result = d.post("/policies/run", data={"token": token(preview)})
    assert "Approve and send" in result.text and calls == ["temporary-example"]


def test_private_pipeline_without_model(store, monkeypatch):
    import httpx

    async def forbid_network(*args, **kwargs):
        pytest.fail("Private checks must not contact a remote service")

    monkeypatch.setattr(httpx.AsyncClient, "send", forbid_network)
    monkeypatch.setattr(store, "now", lambda: SAT + 60)
    service = Service.private_service(store, None, "reports", private=("supplier",))
    store.decide(pay("refused", 101, "private memo"))
    assert service.analysis_due()
    asyncio.run(service.analyse("thirdkey"))
    assert store.last_report()["local_rules"]
    service.check_letter("director", "Please do not call. Use the new address.")
    asyncio.run(service.read_letter("director"))
    assert service.letters["director"]["signs"]
    assert service.letters["director"]["model"] == "local rules"
    assert not service.infer

    async def policy_client(prompt):
        pytest.fail("No policy request expected")

    app = create_app(store, service, CODES, policy_infer=policy_client)
    c = TestClient(app)
    sign_in(c, "director", CODES["director"])
    assert "Local report" in c.get("/app/analysis").text
    assert "Local check" in c.get("/app/letters").text
    assert "Private terms blocked" in c.post("/policies/preview", data={
        "action": "compile", "instructions": "One payment per supplier"}).text
    assert c.post("/policies/preview", headers={"origin": "http://another-site"},
                  data={"action": "audit"}).status_code == 403


def test_mandatory_local_model_unavailable(store, monkeypatch):
    monkeypatch.setattr(store, "now", lambda: SAT + 60)

    class Signer:
        def refuse(self, pid):
            assert pid == "private"

    service = Service.private_service(store, Signer(), "on")
    asyncio.run(service._handle(pay("private")))
    assert store.verdict("private") == "refused"
    assert "unavailable" in store.snapshot()["decisions"][0]["reasons"][0]


def test_model_runs_in_process_and_stays_separate_from_overpay(store, monkeypatch, tmp_path):
    import sys
    from types import SimpleNamespace

    seen = []

    class FakeModel:
        def __init__(self, **kwargs):
            assert kwargs["model_path"] == str(path)

        def create_chat_completion(self, messages, **kwargs):
            prompt = messages[0]["content"]
            seen.append(prompt)
            reply = ('{"suspicious":false,"reason":"ok"}' if "suspicious" in prompt
                     else '{"signs":[],"summary":"reviewed","findings":[]}')
            return {"choices": [{"message": {"content": reply}}]}

    class Signer:
        def sign(self, pid):
            assert pid == "local"

    monkeypatch.setitem(sys.modules, "llama_cpp", SimpleNamespace(Llama=FakeModel))
    monkeypatch.setattr(store, "now", lambda: SAT + 60)
    path = tmp_path / "fixture.gguf"
    path.touch()
    service = Service.private_service(store, Signer(), "on", str(path))
    asyncio.run(service._handle(pay("local", memo="invoice")))
    service.check_letter("director", "Please pay the invoice.")
    asyncio.run(service.read_letter("director"))
    asyncio.run(service.analyse("director"))
    assert len(seen) == 3 and store.verdict("local") == "signed"
    assert store.last_report()["model"] == "local model"
    assert service.letters["director"]["model"] == "local model"


def test_demo_clock_and_approval_log(store, monkeypatch):
    monkeypatch.setattr(time, "time", lambda: SAT)
    activate(store, {"max_payments_per_payee_24h": 1})
    assert store.decide(pay("a")) == "reserved"
    assert store.may_sign(pay("a"))
    assert store.check(pay("b"))
    store.move_clock(DAY)
    assert not store.check(pay("b"))
    assert store.audit_intact()


def test_architect_privacy_explanations_and_approval(store):
    calls = []
    reason = "Contractors change often. A 20% cap limits first-week exposure."
    answer = {"rules": {"new_recipient_days": 7, "new_recipient_cap_pct": 20},
              "reasons": {"new_recipient_days": reason}}

    async def infer(prompt):
        calls.append(prompt)
        return {"description": json.dumps(answer)}

    app = create_app(store, Service(store, None, None), CODES, policy_infer=infer)
    d, a = TestClient(app), TestClient(app)
    for client, name in ((d, "director"), (a, "accountant")):
        sign_in(client, name, CODES[name])
    store.decide(pay("private-id", 1, "unshared-memo"), now=SAT)
    page = d.get("/policies").text
    assert 'id="business"' in page and 'name="business"' not in page
    assert a.post("/policies/architect", data={"tags": "Contractors"}).status_code == 403
    for data in ({"tags": "Secret Ltd"}, {"tags": "Commerce", "language": "secret"}, {}):
        assert d.post("/policies/architect", data=data).status_code == 400
    preview = d.post("/policies/architect", data={"tags": ["Contractors", "Software and IT"],
                                                "language": "Russian", "business": "Secret Ltd 5432 ZEC"})
    assert not calls and "Secret Ltd" not in preview.text
    draft = d.post("/policies/run", data={"token": token(preview)})
    assert len(calls) == 1 and "Contractors" in calls[0] and "Russian" in calls[0]
    assert not any(x in calls[0] for x in ("Secret Ltd", "5432", "u1secretaddress", "unshared-memo", "private-label"))
    assert reason in draft.text and store.policies() == (0, {}, None)
    d.post("/policies/propose", data={"token": token(draft)})
    assert reason in a.get("/policies").text and not store.check(pay("x"), SAT)
    assert d.post("/policies/1/resolve", data={"action": "confirm"}).status_code == 400
    assert reason in a.post("/policies/1/resolve", data={"action": "confirm"}).text
    assert store.check(pay("x"), SAT) and store.audit_intact()


@pytest.mark.parametrize("why", [{}, {"require_memo": ""}, {"wrong": "oops"}, {"require_memo": 123}])
def test_incomplete_architect_reply(why):
    from thirdkey.architect import parse_architecture
    with pytest.raises(ValueError):
        parse_architecture(json.dumps({"rules": {"require_memo": True}, "reasons": why}), {})


def test_manual_offline(store):
    app = create_app(store, Service(store, None, None), CODES)
    d, a = TestClient(app), TestClient(app)
    for client, name in ((d, "director"), (a, "accountant")):
        sign_in(client, name, CODES[name])
    assert "Review manual changes" in d.get("/policies").text
    data = dict(version=0, require_memo="yes", night_start=22, night_end=6, night_limit_multiplier=0.5,
                weekend_limit_multiplier=0.6, cooloff_after_refusals=3, cooloff_hours=6,
                new_recipient_days=5, new_recipient_cap_pct=25, max_payments_per_payee_24h=2)
    assert a.post("/policies/manual", data=data).status_code == 403
    for invalid in ({"version": 0, "night_start": 12}, dict(data, night_end=22),
                    dict(data, weekly_zat=99), dict(data, weekend_limit_multiplier="nan"),
                    dict(data, night_limit_multiplier=2), dict(data, cooloff_hours="")):
        assert d.post("/policies/manual", data=invalid).status_code == 400
    draft = d.post("/policies/manual", data=data)
    assert store.policies() == (0, {}, None)
    d.post("/policies/propose", data={"token": token(draft)})
    assert not store.check(pay("before"), SAT)
    assert d.post("/policies/1/resolve", data={"action": "confirm"}).status_code == 400
    a.post("/policies/1/resolve", data={"action": "confirm"})
    assert len(store.policies()[1]) == 9 and store.check(pay("after"), SAT)
    assert d.post("/policies/manual", data=data).status_code == 400
    draft = d.post("/policies/manual", data={"version": 1, "weekend_limit_multiplier": "0.25"})
    d.post("/policies/propose", data={"token": token(draft)})
    assert store.policies()[2]["rules"] == dict(store.policies()[1], weekend_limit_multiplier=0.25)
