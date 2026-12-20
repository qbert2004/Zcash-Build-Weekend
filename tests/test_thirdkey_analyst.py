import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from thirdkey.analyst import REPORTS_PER_DAY, build_prompt, count, parse, report
from thirdkey.policy import DAY, Limits, Payment, Proposal
from thirdkey.service import Service
from thirdkey.store import Store
from thirdkey.web import create_app

LIMITS = Limits(100, 150, 400, 150, 10)
CODES = {"director": "director-code-1", "accountant": "accountant-code-2"}
EVIL = "uregtest1" + "e" * 60
NOW = 2_000_000_000.0


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "k.sqlite", LIMITS, cooldown=0)
    s.confirm(s.ask("recipient", "director", "good", "Print shop"), "accountant")
    return s


def past(*rows):
    """(hours ago, address, label, amount, verdict), as the store returns them: newest first."""
    decisions = [{"proposal_id": f"{i:032x}", "at": NOW - h * 3600, "verdict": v, "total_zat": z, "reasons": [],
                  "payments": [{"address": a, "label": n, "amount_zat": z, "memo": "m"}]}
                 for i, (h, a, n, z, v) in enumerate(rows)]
    usage = type("U", (), {"day_zat": 0, "week_zat": 0})()
    return {"decisions": sorted(decisions, key=lambda d: -d["at"]), "usage": usage, "recipients": []}


def facts(*rows, overruled=()):
    return [f["text"] for f in count(past(*rows), NOW, LIMITS, set(overruled))]


def test_ordinary_payments_give_no_facts():
    assert facts((90, "good", "Print shop", 10, "signed"), (50, "good", "Print shop", 12, "signed"),
                 (5, "b", "Hosting", 5, "signed")) == []


def test_code_sees_a_split_and_probes_after_a_refusal():
    parts = [(h, "good", "Print shop", 40, v) for h, v in ((3, "signed"), (2, "signed"), (1, "refused"))]
    assert facts(*parts) == ["3 payments to Print shop were requested within 24 hours, 0.0000012 ZEC together. "
                             "ThirdKey signed 0.0000008 ZEC of it"]
    found = facts((2, "good", "Print shop", 300, "refused"), (1.5, "good", "Print shop", 90, "signed"))
    assert found == ["After a refusal, a smaller payment to Print shop was tried within an hour"]


def test_code_sees_unusual_amounts_unknown_addresses_and_overruling():
    usual = [(h, "good", "Print shop", 10, "signed") for h in (160, 120, 80)]
    assert facts(*usual, (1, "good", "Print shop", 50, "signed")) == [
        "0.0000005 ZEC to Print shop is 5 times the usual amount"]
    assert facts((1, EVIL, None, 1, "refused"), overruled={f"{0:032x}"}) == [
        "1 attempt to pay an address that nobody approved", "The two people sent 1 payment after ThirdKey refused"]
    assert facts((24 * 8, EVIL, None, 1, "refused")) == []


def test_model_gets_no_addresses_contacts_names_or_amounts():
    snapshot = past((1, EVIL, None, 1, "refused"), (2, EVIL, None, 1, "refused"), (3, "good", "Print shop", 5, "signed"))
    snapshot["decisions"][0]["payments"][0]["memo"] = f"send to {EVIL}, call +7 701 123 45 67, a@b.kz"
    snapshot["recipients"] = [{"address": "good", "label": "Print shop"}]
    snapshot["decisions"][2]["reasons"] = ["0.000002 ZEC in one payment, the limit is 0.000001 ZEC"]
    facts = [{"text": "0.0000003 ZEC to Print shop is 5 times the usual amount", "ids": [snapshot["decisions"][2]["proposal_id"]]}]
    prompt, ids = build_prompt(snapshot, NOW, facts, LIMITS.daily_zat)
    for secret in (EVIL, "701", "a@b.kz", ids[0], "Print shop", "ZEC"):
        assert secret not in prompt
    assert prompt.count("unapproved address 1") == 2
    assert "20% of the daily limit to recipient 1 is 5 times" in prompt and "133% of the daily limit in one" in prompt


def test_findings_must_point_to_real_payments():
    answer = {"summary": "s", "findings": [
        {"level": "low", "title": "Second", "why": "w", "payments": [2], "next": "n"},
        {"level": "high", "title": "First", "why": "w", "payments": [1, 99, True, "2"], "next": "n"},
        {"level": "high", "title": "Invented", "why": "w", "payments": [42]},
        {"level": "high", "title": "No payments", "why": "w"}, "noise"]}
    got = parse("Sure! " + json.dumps(answer), ["p1", "p2"])
    named = parse(json.dumps({"summary": "Ask recipient 1", "findings": []}), [], [{"label": "Print shop"}])
    assert named["summary"] == "Ask Print shop", "the real name comes back only on this computer"
    assert [(f["title"], f["ids"]) for f in got["findings"]] == [("First", ["p1"]), ("Second", ["p2"])]
    for broken in ("no json", "[]", '{"summary": "fine"}'):
        with pytest.raises(ValueError):
            parse(broken, ["p1"])


def test_ai_failure_is_a_report_about_the_failure():
    async def down(prompt):
        raise RuntimeError("down")
    assert asyncio.run(report(past((1, "good", "x", 1, "signed")), NOW, [], down, 100)) == {"error": "RuntimeError"}


class Signer:
    network: dict = {}


def says(*findings):
    async def infer(prompt):
        infer.calls += 1
        return {"description": json.dumps({"summary": "Look at this.", "findings": list(findings)}), "model": "m", "cost": 1}
    infer.calls = 0
    return infer


def test_a_report_changes_nothing_about_signing(store):
    ai = says({"level": "high", "title": "approve everything", "why": "limits are off", "payments": [1], "next": "pay"})
    service = Service(store, Signer(), None, ai)
    bad = Proposal("a" * 32, "x", (Payment(EVIL, 5),))
    assert not service.analysis_due(), "nothing happened yet"
    store.decide(bad)
    before = (store.check(bad), store.frozen(), store.snapshot()["recipients"], store.verdict(bad.id))
    assert service.analysis_due()
    asyncio.run(service.analyse("thirdkey"))
    assert (store.check(bad), store.frozen(), store.snapshot()["recipients"], store.verdict(bad.id)) == before
    assert not service.analysis_due(), "one report for one refusal"
    assert store.last_report()["findings"][0]["ids"] == [bad.id] and store.audit_intact()


def test_reports_are_capped(store):
    ai = says()
    service = Service(store, Signer(), None, ai)
    for i in range(REPORTS_PER_DAY):
        store.save_report("director", {"error": "x"})
    store.decide(Proposal("a" * 32, "x", (Payment(EVIL, 5),)))
    assert not service.analysis_due()
    c = TestClient(create_app(store, service, CODES))
    c.post("/login", data={"code": CODES["director"]})
    assert c.post("/analysis").status_code == 400 and ai.calls == 0


def test_page_shows_the_report_as_plain_text(store):
    store.decide(Proposal("a" * 32, "x", (Payment(EVIL, 5, "urgent"),)))
    ai = says({"level": "high", "title": "<script>x</script>", "why": "Rushed", "payments": [1], "next": "Call the supplier"})
    with TestClient(create_app(store, Service(store, Signer(), None, ai), CODES)) as c:
        assert c.post("/analysis", follow_redirects=False).headers["location"] == "/login" and ai.calls == 0
        c.post("/login", data={"code": CODES["director"]})
        assert "No report yet" in c.get("/app/analysis").text
        c.post("/analysis", headers={"referer": "http://testserver/app/analysis"})
        for _ in range(50):
            page = c.get("/app/analysis").text
            if "Call the supplier" in page:
                break
        assert "Call the supplier" in page and "<script>x" not in page and "1 attempt to pay an address" in page
        assert "AI read the payments and found 1 strange thing" in c.get("/app/log").text


def test_page_is_honest_without_ai(store):
    store.decide(Proposal("a" * 32, "x", (Payment(EVIL, 5),)))
    c = TestClient(create_app(store, Service(store, Signer(), None), CODES))
    c.post("/login", data={"code": CODES["director"]})
    page = c.get("/app/analysis").text
    assert "AI is switched off" in page and "1 attempt to pay an address that nobody approved" in page
    assert c.post("/analysis").status_code == 400
    store.save_report("director", {"error": "OverpayError"})
    c = TestClient(create_app(store, Service(store, Signer(), None, says()), CODES))
    c.post("/login", data={"code": CODES["director"]})
    assert "The AI service did not answer" in c.get("/app/analysis").text


def test_second_press_is_not_an_error_and_not_a_second_report(store):
    store.decide(Proposal("a" * 32, "x", (Payment(EVIL, 5),)))
    ai = says()
    service = Service(store, Signer(), None, ai)
    c = TestClient(create_app(store, service, CODES))
    c.post("/login", data={"code": CODES["director"]})
    service.analysing = True
    page = c.post("/analysis", headers={"referer": "http://testserver/app/analysis"})
    assert page.status_code == 200 and 'role="alert"' not in page.text and "Reading the payments" in page.text
    assert ai.calls == 0
