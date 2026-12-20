import base64
import sys
import time

import pytest
from fastapi.testclient import TestClient

from thirdkey.demo import Demo
from thirdkey.policy import DAY, Fee, Limits, Payment, Proposal
from thirdkey.service import Service
from thirdkey.store import Store
from thirdkey.web import create_app, outcome

CODES = {"director": "director-code-1", "accountant": "accountant-code-2"}
SHOP, FEE = "u1shop" + "a" * 40, "u1fee" + "b" * 40
PID = "a" * 32


@pytest.fixture
def lab(tmp_path):
    """The panel in demo mode, with a script in place of the real vault."""
    script = tmp_path / "scenario.py"
    script.write_text(
        "import sys\nprint('do\\tThe accountant asks')\nprint(\"ok\\tAccountant's key signed: 1 of 2\")\n"
        f"print('refused\\t{PID}')\nprint('blocked\\tno money moved')\nprint('noise ' + ' '.join(sys.argv[1:]))\n"
        "open(sys.argv[0] + '.args', 'w').write('\\n'.join(sys.argv[1:]))\n", encoding="utf-8")
    store = Store(tmp_path / "k.sqlite", Limits(100, 150, 400, 150, 10), cooldown=DAY, fee=Fee(FEE, 5, 30))
    demo = Demo([sys.executable, str(script)], SHOP)
    client = TestClient(create_app(store, Service(store, None, None), CODES, demo=demo))
    return store, demo, client, script


def finish(demo):
    end = time.monotonic() + 20
    while demo.running and time.monotonic() < end:
        time.sleep(0.02)
    assert not demo.running


def test_demo_pages_exist_only_in_demo_mode(tmp_path, lab):
    store = Store(tmp_path / "n.sqlite", Limits(100, 150, 400, 150, 10))
    plain = TestClient(create_app(store, Service(store, None, None), CODES))
    assert plain.post("/demo/enter/director").status_code == 404
    assert plain.post("/demo/clock").status_code == 404
    plain.post("/login", data={"code": CODES["director"]})
    assert "Attack lab" not in plain.get("/app/overview").text
    _, _, client, _ = lab
    client.post("/demo/enter/director")
    assert "Attack lab" in client.get("/app/demo").text


def test_scenario_needs_sign_in_and_shows_why_it_was_refused(lab):
    store, demo, client, _ = lab
    client.post("/demo/run/split")
    assert not demo.title
    store.decide(Proposal(PID, "x", (Payment("evil", 5),)))
    client.post("/demo/enter/accountant")
    client.post("/demo/run/newaddress")
    finish(demo)
    page = client.get("/app/demo").text
    assert "ThirdKey refused. Recipient is not on the approved list" in page
    assert "Stopped. No money moved." in page and "noise" not in page


def test_typed_payment_never_reaches_a_shell_as_text(lab):
    _, demo, client, script = lab
    client.post("/demo/enter/accountant")
    memo = "$(rm -rf /); `id` ‘hi’"
    client.post("/demo/pay", data={"address": SHOP, "amount": "0,25", "memo": memo})
    finish(demo)
    scenario, address, zat, coded = script.with_name(script.name + ".args").read_text().split("\n")
    assert (scenario, address, zat) == ("custom", SHOP, "25000000")
    assert base64.b64decode(coded).decode() == memo and coded.isascii() and "$" not in coded


@pytest.mark.parametrize("address, amount", [
    ("u1; rm -rf ~ " + "a" * 30, "1"), (SHOP, "0"), (SHOP, "-1"), (SHOP, "NaN"), (SHOP, "many"), (SHOP, "1e30")])
def test_bad_typed_payment_is_refused(lab, address, amount):
    _, demo, client, _ = lab
    client.post("/demo/enter/accountant")
    assert client.post("/demo/pay", data={"address": address, "amount": amount}).status_code == 400
    assert not demo.title


def test_one_scenario_at_a_time(lab):
    _, demo, client, _ = lab
    client.post("/demo/enter/accountant")
    demo.running = True
    page = client.post("/demo/run/split")
    assert page.status_code == 400 and "Wait until the current scenario ends" in page.text
    assert not demo.start("no-such-scenario")


def test_offline_vault_is_reported(tmp_path):
    demo = Demo([str(tmp_path / "missing")])
    assert demo.start("split")
    finish(demo)
    assert demo.lines[-1][0] == "fail"


def test_demo_clock_ends_the_waiting_period_and_the_day(lab, tmp_path):
    store, _, client, _ = lab
    for address in (SHOP, FEE):
        store.confirm(store.ask("recipient", "director", address, "x"), "accountant")
    fee = Proposal("b" * 32, "x", (Payment(FEE, 5),))
    assert "Recipient is new" in store.check(fee)[0]
    client.post("/demo/enter/director")
    client.post("/demo/clock")
    assert store.check(fee) == [] and store.decide(fee) == "reserved"
    assert store.snapshot()["usage"].day_zat == 5
    client.post("/demo/clock")
    assert store.snapshot()["usage"].day_zat == 0 and store.audit_intact()
    again = Store(store.path, store.limits)
    assert again.now() - time.time() > 1.9 * DAY


def test_outcome_tells_what_the_vault_did():
    signed, refused = {"proposal_id": "1", "verdict": "signed"}, {"proposal_id": "1", "verdict": "refused"}
    seen = lambda status: {"1": {"status": status, "signatures": 1}}
    assert outcome(signed, seen("Broadcast"))[1] == "Paid"
    assert outcome(refused, seen("Broadcast"))[1] == "Paid by the two people"
    assert outcome(refused, seen("Open"))[1] == "Waiting, 1 of 2 signatures"
    assert outcome(refused, {"1": {"status": "Approved", "signatures": 2}})[1].startswith("Both")
    assert outcome(refused, seen("Rejected"))[0] == "closed"
    assert outcome(signed, {}) is None
