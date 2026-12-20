import base64
import sys
import time

import pytest
from fastapi.testclient import TestClient

from tests.signin import sign_in
from thirdkey.demo import Demo
from thirdkey.policy import DAY, Fee, Limits, Payment, Proposal
from thirdkey.service import Service
from thirdkey.store import Store
from thirdkey.web import create_app, outcome, still_open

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
    sign_in(plain, "director", CODES["director"])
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
    scenario, who, address, zat, coded = script.with_name(script.name + ".args").read_text().split("\n")
    assert (scenario, who, address, zat) == ("create", "accountant", SHOP, "25000000")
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
        store.confirm(store.ask("recipient", "director", address, address[:5]), "accountant")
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
    signed, refused = ({"proposal_id": "1", "verdict": v, "at": 1000} for v in ("signed", "refused"))
    seen = lambda status: {"1": {"status": status, "signatures": 1, "block": 7}}
    assert outcome(signed, {"1": {"status": "Broadcast", "signatures": 2, "block": None}})[1].startswith("Sent")
    assert outcome(signed, seen("Broadcast"))[1] == "Paid"
    assert outcome(refused, seen("Broadcast"))[1] == "Paid by the two people"
    assert outcome(refused, seen("Open"))[1] == "Waiting, 1 of 2 signatures"
    assert outcome(refused, {"1": {"status": "Approved", "signatures": 2}}, 1060)[1].startswith("Both")
    assert outcome(signed, {"1": {"status": "Approved", "signatures": 2}}, 1200)[1] == "Signed, but never sent"
    assert outcome(refused, seen("Rejected"))[0] == "closed"
    assert outcome(signed, {}) is None


class Vault:
    """What the key's Zafe member reports: one payment, created and signed by the director."""
    def __init__(self, **changes):
        self.network = {PID: {"status": "Open", "signatures": 1, "author": "d1", "approved": ["d1"],
                              "declined": ["bot"], **changes}}


@pytest.fixture
def pair(lab):
    """A refused payment of the director that the accountant can approve."""
    store, _, _, script = lab
    store.decide(Proposal(PID, "d1", (Payment("u1evil", 5, "<b>Equipment</b>"),)))
    demo = Demo([sys.executable, str(script)], SHOP, {"director": "d1", "accountant": "a1"})
    service = Service(store, Vault(), None)
    client = TestClient(create_app(store, service, CODES, demo=demo))
    args = lambda: script.with_name(script.name + ".args").read_text().split("\n")
    return store, demo, client, args


def test_second_person_sees_the_whole_payment_and_approves_it(pair):
    _, demo, client, args = pair
    client.post("/demo/enter/accountant")
    for page in ("pay", "overview"):
        text = client.get(f"/app/{page}").text
        assert "Needs your approval" in text and "u1evil" in text and "asked by the director" in text
        assert "Recipient is not on the approved list" in text and "<b>Equipment</b>" not in text
    client.post(f"/demo/payments/{PID}/approve")
    finish(demo)
    assert args() == ["approve", "accountant", PID]
    assert "Needs your approval" not in client.get("/app/pay").text, "a finished payment is not offered again"
    assert client.post(f"/demo/payments/{PID}/approve").status_code == 400


def test_one_person_cannot_give_both_signatures(pair):
    _, demo, client, args = pair
    client.post("/demo/enter/director")
    page = client.get("/app/pay").text
    assert "Waiting for the other person" in page and "/approve" not in page and "Cancel payment" in page
    assert client.post(f"/demo/payments/{PID}/approve").status_code == 400 and not demo.title
    client.post(f"/demo/payments/{PID}/decline")
    finish(demo)
    assert args() == ["cancel", "director", PID]


def test_second_person_can_decline(pair):
    _, demo, client, args = pair
    client.post("/demo/enter/accountant")
    client.post(f"/demo/payments/{PID}/decline")
    finish(demo)
    assert args() == ["decline", "accountant", PID]


def test_payment_answers_need_sign_in_and_a_known_payment(pair):
    _, demo, client, _ = pair
    client.post(f"/demo/payments/{PID}/approve")
    client.post("/demo/enter/accountant")
    for pid, word in (("b" * 32, "approve"), (PID, "send"), ("--home", "approve"), (PID, "cancel")):
        assert client.post(f"/demo/payments/{pid}/{word}").status_code == 400
    assert not demo.title


@pytest.mark.parametrize("changes", [{"status": "Broadcast"}, {"status": "Rejected"}, {"signatures": 2}])
def test_closed_payments_are_not_offered(changes):
    decision = {"proposal_id": PID, "verdict": "refused"}
    demo = Demo([], "", {"director": "d1", "accountant": "a1"})
    assert still_open([decision], Vault(**changes).network, demo) == []
    assert still_open([decision], Vault().network, demo)[0]["votes"] == {"director": "yes", "accountant": ""}


def test_address_of_a_real_wallet_is_explained(tmp_path):
    shop, stranger, real = "uregtest1shop" + "a" * 40, "uregtest1new" + "a" * 40, "u1real" + "a" * 40
    store = Store(tmp_path / "n.sqlite", Limits(100, 150, 400, 150, 10))
    demo = Demo([str(tmp_path / "missing")], shop, {}, stranger)
    client = TestClient(create_app(store, Service(store, None, None), CODES, demo=demo))
    client.post("/demo/enter/director")
    assert f'value="{stranger}"' in client.get("/app/pay").text
    for path, data in (("/demo/pay", {"address": real, "amount": "0.1"}), ("/recipients", {"address": real, "label": "Me"})):
        page = client.post(path, data=data)
        assert page.status_code == 400 and "They start with uregtest1" in page.text
    assert not demo.title and store.snapshot()["requests"] == []
    client.post("/recipients", data={"address": stranger, "label": "New supplier"})
    assert len(store.snapshot()["requests"]) == 1


def test_signed_but_never_sent_payment_can_be_cancelled_by_its_author(lab):
    store, demo, _, script = lab
    store.confirm(store.ask("recipient", "director", SHOP, "Print shop"), "accountant")
    store.decide(Proposal(PID, "d", (Payment(SHOP, 5),)), now=store.now() + DAY)
    store.move_clock(DAY + 600)
    demo.members = {"director": "d", "accountant": "c"}

    class Vault:
        network = {PID: {"status": "Approved", "signatures": 2, "txid": None, "block": None, "author": "d",
                         "approved": ["d", "bot"], "declined": []}}
    client = TestClient(create_app(store, Service(store, Vault(), None), CODES, demo=demo))
    decision = store.snapshot()["decisions"][0]
    assert not still_open([decision], Vault.network, demo, decision["at"] + 10), "it may still be on its way"
    client.post("/demo/enter/accountant")
    page = client.get("/app/overview").text
    assert "Signed, but never sent" in page and "The director can cancel it" in page
    assert client.post(f"/demo/payments/{PID}/decline").status_code == 400 and not demo.title
    client.post("/demo/enter/director")
    assert client.post(f"/demo/payments/{PID}/approve").status_code == 400
    client.post(f"/demo/payments/{PID}/decline")
    finish(demo)
    assert (script.parent / "scenario.py.args").read_text().split() == ["cancel", "director", PID]


def test_password_closes_the_one_click_entrance(lab):
    store, demo, guest, _ = lab
    guest.post("/demo/enter/director")
    assert 'action="/demo/enter/accountant"' in guest.get("/app/overview").text, "one viewer can play both"
    director = TestClient(guest.app)
    sign_in(director, "director")
    assert guest.get("/app/overview", follow_redirects=False).headers["location"] == "/login"
    assert guest.post("/demo/enter/director").url.path == "/login"
    assert "/demo/enter/" not in director.get("/app/overview").text
    page = guest.get("/login").text
    assert "Try as the accountant" in page and "Try as the director" not in page


def test_second_person_gets_the_approve_button_and_the_first_one_learns_why_not(lab):
    store, demo, _, _ = lab
    store.confirm(store.ask("recipient", "director", SHOP, "Print shop"), "accountant")
    demo.members = {"director": "d", "accountant": "c"}

    class Vault:
        network = {}
    app = create_app(store, Service(store, Vault(), None), CODES, demo=demo)
    director, accountant = TestClient(app), TestClient(app)
    sign_in(director, "director"), sign_in(accountant, "accountant")
    assert "ThirdKey waits for its fee" in director.get("/app/pay").text
    store.credit_fees([Proposal("f" * 32, "d", (Payment(FEE, 5),))])
    assert "so the accountant does not have to confirm" in director.get("/app/pay").text
    store.decide(Proposal(PID, "d", (Payment(SHOP, 101),)))
    Vault.network[PID] = {"status": "Open", "signatures": 1, "txid": None, "block": None, "author": "d",
                          "approved": ["d"], "declined": []}
    assert "Director is waiting for you" in accountant.get("/app/rules").text
    assert f'/demo/payments/{PID}/approve' in accountant.get("/app/pay").text
    assert f'/demo/payments/{PID}/approve' not in director.get("/app/pay").text


def test_payment_larger_than_the_vault_is_explained(lab):
    store, demo, _, _ = lab

    class Vault:
        network = {}

        def balance(self):
            return {"total_zat": 300_000_000, "height": 9}

        def proposals(self):
            return [], []

        def refill(self):
            pass
    with TestClient(create_app(store, Service(store, Vault(), None), CODES, 0.01, demo)) as client:
        client.post("/demo/enter/director")
        end = time.monotonic() + 10
        while "3 ZEC" not in client.get("/app/overview").text and time.monotonic() < end:
            time.sleep(0.02)
        page = client.post("/demo/pay", data={"address": SHOP, "amount": "500"})
    assert "The vault has only 3 ZEC" in page.text and not demo.title


def test_payment_by_two_people_is_listed_as_paid(lab):
    store, demo, _, _ = lab
    store.decide(Proposal(PID, "d", (Payment("evil", 5),)))
    demo.members = {"director": "d", "accountant": "a"}

    class Vault:
        network = {PID: {"status": "Open", "signatures": 1, "txid": None, "block": None, "author": "d",
                         "approved": ["d"], "declined": []}}
    client = TestClient(create_app(store, Service(store, Vault(), None), CODES, demo=demo))
    client.post("/demo/enter/director")
    page = client.get("/app/payments").text
    assert '<span class="stamp">Waiting</span>' in page and "Director signed" in page and "Accountant has not signed" in page
    assert "ThirdKey refused" in page
    assert "Nothing here yet" in client.get("/app/payments?show=paid").text
    Vault.network[PID].update(status="Broadcast", signatures=2, txid="f" * 64, block=7)
    page = client.get("/app/payments?show=paid").text
    assert '<span class="stamp">Paid</span>' in page and "director and accountant both signed" in page
    assert "Recipient is not on the approved list" in page


def test_testnet_vault_has_payments_by_hand_but_no_attack_lab(lab):
    store, _, _, _ = lab
    demo = Demo(["true"], lab=False)
    client = TestClient(create_app(store, Service(store, None, None), CODES, demo=demo))
    client.post("/demo/enter/director")
    assert client.get("/app/pay").status_code == 200 and "/app/demo" not in client.get("/app/overview").text
    assert client.get("/app/demo").url.path == "/app/overview" and "/app/demo" not in client.get("/").text
    assert not demo.start("fee")
    assert not demo.wrong_network("utest1abc") and "utest1" in demo.wrong_network("u1abc")
