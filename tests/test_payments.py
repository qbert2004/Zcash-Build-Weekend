"""Payment detection: an invoice is paid only when the wallet says so."""

import asyncio
import sqlite3
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app import database, main, payments, zecd_client
from app.models import LineItem
from app.zcash_utils import encode_memo_base64, generate_invoice_memo, validate_zcash_address

D = Decimal


def pay(amount, confirmations, address="utest1a", txid="tx"):
    return zecd_client.Payment(address, txid, D(amount), confirmations)


T0 = datetime(2026, 12, 19, 12, 0, tzinfo=timezone.utc)
EXPIRES = T0 + timedelta(minutes=15)


@pytest.mark.parametrize("received, expected", [
    ([], "waiting"),
    ([pay("0.5", 9)], "underpaid"),
    ([pay("1", 0)], "confirming"),
    ([pay("1", 2)], "confirming"),
    ([pay("1", 3)], "paid"),
    ([pay("2", 3)], "paid"),
    ([pay("0.4", 3), pay("0.6", 5)], "paid"),
    ([pay("0.4", 3), pay("0.6", 0)], "confirming"),
    ([pay("1", 9, address="utest1other")], "waiting"),
])
def test_evaluate(received, expected):
    state, txid = payments.evaluate(D("1"), "utest1a", received)
    assert state.status == expected
    assert (txid is not None) == (expected == "paid")


@pytest.mark.parametrize("received, seen, at, expected, counted, late", [
    # seen in time, confirmed after the expiry: counts
    ([pay("1", 3)], {"tx": T0}, EXPIRES + timedelta(hours=1), "paid", "1", "0"),
    ([pay("1", 1)], {"tx": T0}, EXPIRES + timedelta(hours=1), "confirming", "1", "0"),
    # nothing, or only part, before the expiry
    ([], {}, EXPIRES + timedelta(seconds=1), "expired", "0", "0"),
    ([pay("0.4", 9)], {"tx": T0}, EXPIRES + timedelta(seconds=1), "expired", "0.4", "0"),
    # seen after the expiry: late, never paid by itself
    ([pay("1", 9)], {"tx": EXPIRES + timedelta(seconds=1)}, EXPIRES + timedelta(hours=1), "expired", "0", "1"),
    ([pay("0.4", 9, txid="a"), pay("0.6", 9, txid="b")], {"a": T0, "b": EXPIRES + timedelta(minutes=1)},
     EXPIRES + timedelta(hours=1), "expired", "0.4", "0.6"),
    # before the expiry nothing is late yet
    ([pay("1", 0)], {}, T0, "confirming", "1", "0"),
])
def test_evaluate_with_expiry(received, seen, at, expected, counted, late):
    state, _ = payments.evaluate(D("1"), "utest1a", received, EXPIRES, seen, at)
    assert (state.status, state.received, state.late) == (expected, D(counted), D(late))


class FakeZecd:
    """Answers RPC calls in the format documented at https://zecd.org/rpc/."""

    def __init__(self):
        self.chain, self.issued, self.down = "test", 0, False
        self.can_spend, self.wallets_used = False, set()
        self.ledgers = {"merchant": [], "zecpay": []}

    @property
    def transactions(self):
        return self.ledgers["merchant"]

    async def rpc(self, method, *params, wallet=""):
        if self.down:
            raise zecd_client.WalletError("offline")
        if method == "getblockchaininfo":
            return {"chain": self.chain}
        self.wallets_used.add(wallet)
        if method == "getwalletinfo":
            return {"walletname": wallet, "private_keys_enabled": self.can_spend}
        if method == "getnewaddress":
            self.issued += 1
            return f"utest1{wallet}{self.issued}"
        _, count, skip = params
        return self.ledgers[wallet][skip:skip + count]

    def receive(self, address, amount, confirmations, category="receive", time=0, wallet="merchant"):
        ledger = self.ledgers[wallet]
        ledger.append({"category": category, "address": address, "amount": amount,
                       "confirmations": confirmations, "txid": f"tx{len(ledger)}", "time": time})


class Clock:
    def __init__(self):
        self.at = datetime.now(timezone.utc)

    def __call__(self):
        return self.at

    def advance(self, minutes):
        self.at += timedelta(minutes=minutes)


@pytest.fixture
def shop(monkeypatch, tmp_path):
    zecd = FakeZecd()
    monkeypatch.setattr(database, "DATABASE_PATH", str(tmp_path / "test.db"))
    monkeypatch.setattr(zecd_client, "_rpc", zecd.rpc)
    monkeypatch.setattr(payments, "DEMO_MODE", False)
    monkeypatch.setattr(main, "DEMO_MODE", False)
    clock = Clock()
    monkeypatch.setattr(payments, "now", clock)

    ai_calls = []

    async def parse(_description):
        ai_calls.append("parse")
        return [LineItem(description="Coffee", quantity=1, unit_price_kzt=D("1000"))], 0.02

    async def rate():
        return D("100000")

    async def receipt_text(**_):
        ai_calls.append("receipt")
        return "Thank you"

    monkeypatch.setattr(main, "parse_invoice_description", parse)
    monkeypatch.setattr(main, "get_zec_kzt_rate", rate)
    monkeypatch.setattr(main, "generate_receipt_text", receipt_text)
    with TestClient(main.app, follow_redirects=False) as client:
        client.zecd, client.clock, client.ai_calls = zecd, clock, ai_calls
        yield client


def new_invoice(shop):
    response = shop.post("/create", data={"description": "coffee 1000 KZT"})
    return shop.get("/api/invoice/" + response.headers["location"].split("/")[-1]).json()


def test_real_payment_flow(shop):
    invoice = new_invoice(shop)
    status_url = f"/api/invoice/{invoice['id']}/payment"
    receipt_url = f"/receipt/{invoice['id']}"
    assert invoice["address"] in invoice["payment_uri"]
    assert shop.get(status_url).json()["status"] == "waiting"

    shop.zecd.receive(invoice["address"], D(invoice["payment_zec"]), 1)
    assert shop.get(status_url).json()["status"] == "confirming"
    assert shop.get(receipt_url).headers["location"] == f"/checkout/{invoice['id']}"

    shop.zecd.transactions[0]["confirmations"] = 3
    assert shop.get(status_url).json()["status"] == "paid"
    receipt = shop.get(receipt_url)
    assert receipt.status_code == 200 and "tx0" in receipt.text and "Simulated" not in receipt.text


def test_each_invoice_needs_its_own_payment(shop):
    first, second = new_invoice(shop), new_invoice(shop)
    assert first["address"] != second["address"]
    shop.zecd.receive(first["address"], D(first["payment_zec"]), 5)
    shop.get("/")  # the dashboard records payments even if no checkout page is open
    assert shop.get(f"/api/invoice/{first['id']}").json()["status"] == "paid"
    assert shop.get(f"/api/invoice/{second['id']}").json()["status"] == "pending"


def test_nobody_can_mark_an_invoice_paid_by_hand(shop):
    invoice = new_invoice(shop)
    assert shop.post(f"/invoice/{invoice['id']}/pay").status_code == 404
    assert shop.get(f"/api/invoice/{invoice['id']}").json()["status"] == "pending"


def test_outgoing_and_expired_transactions_do_not_count(shop):
    invoice = new_invoice(shop)
    shop.zecd.receive(invoice["address"], D("1"), 5, category="send")
    shop.zecd.receive(invoice["address"], D("1"), -1)
    assert shop.get(f"/api/invoice/{invoice['id']}/payment").json()["status"] == "waiting"


def test_wallet_outage_never_changes_a_status(shop):
    invoice = new_invoice(shop)
    shop.zecd.down = True
    assert shop.get(f"/api/invoice/{invoice['id']}/payment").status_code == 503
    assert shop.post("/create", data={"description": "coffee"}).status_code == 503
    page = shop.get("/")
    assert page.status_code == 200 and "Wallet unavailable" in page.text
    assert shop.get(f"/api/invoice/{invoice['id']}").json()["status"] == "pending"


def test_mainnet_wallet_is_refused(shop):
    shop.zecd.chain = "main"
    assert shop.post("/create", data={"description": "coffee"}).status_code == 503


def test_wallet_that_can_spend_is_refused(shop):
    invoice = new_invoice(shop)
    shop.zecd.can_spend = True
    created = shop.post("/create", data={"description": "coffee"})
    assert created.status_code == 503 and "holds spending keys" in created.text
    assert shop.get(f"/api/invoice/{invoice['id']}/payment").status_code == 503
    assert "holds spending keys" in shop.get("/").text


def test_merchant_watch_only_wallet_is_used(shop):
    new_invoice(shop)
    shop.get("/")
    assert shop.zecd.wallets_used == {"merchant"}  # zecpay is asked only about AI packs


def test_demo_mode_is_labelled(shop, monkeypatch):
    monkeypatch.setattr(payments, "DEMO_MODE", True)
    monkeypatch.setattr(main, "DEMO_MODE", True)
    invoice = new_invoice(shop)
    assert shop.zecd.issued == 0
    shop.post(f"/invoice/{invoice['id']}/pay")
    assert "Simulated payment" in shop.get(f"/receipt/{invoice['id']}").text


def test_payments_beyond_the_first_page_are_found(shop):
    for _ in range(500):
        shop.zecd.receive("utest1other", D("1"), 5)
    shop.zecd.receive("utest1last", D("1"), 5)
    assert asyncio.run(zecd_client.received_payments())[-1].address == "utest1last"


def test_memo_follows_zip321():
    assert encode_memo_base64("??>") == "Pz8-"      # "-" instead of "+"
    assert "=" not in encode_memo_base64("a")        # no padding
    memo = generate_invoice_memo("ABC", "Кофейня " * 100)
    assert len(memo.encode()) <= 512 and "�" not in memo


def test_random_text_is_not_an_address():
    assert validate_zcash_address("A" * 40) is False


def status(shop, invoice):
    return shop.get(f"/api/invoice/{invoice['id']}/payment").json()


def test_invoice_expires_after_15_minutes(shop):
    invoice = new_invoice(shop)
    assert "qr-code" in shop.get(f"/checkout/{invoice['id']}").text
    shop.clock.advance(16)
    page = shop.get(f"/checkout/{invoice['id']}").text
    assert "qr-code" not in page and invoice["address"] not in page and "has expired" in page
    assert status(shop, invoice)["status"] == "expired"
    assert "Create a new invoice" in shop.get(f"/invoice/{invoice['id']}").text


def test_expired_invoice_is_renewed_at_todays_rate(shop):
    invoice = new_invoice(shop)
    assert shop.post(f"/invoice/{invoice['id']}/renew").headers["location"] == f"/invoice/{invoice['id']}"
    shop.clock.advance(16)
    renewed_id = shop.post(f"/invoice/{invoice['id']}/renew").headers["location"].split("/")[-1]
    renewed = shop.get(f"/api/invoice/{renewed_id}").json()
    assert renewed_id != invoice["id"] and renewed["address"] != invoice["address"]
    assert renewed["items"] == invoice["items"] and renewed["status"] == "pending"


def test_payment_seen_in_time_counts_when_it_confirms_late(shop):
    invoice = new_invoice(shop)
    shop.clock.advance(14)
    shop.zecd.receive(invoice["address"], D(invoice["payment_zec"]), 0)
    assert status(shop, invoice)["status"] == "confirming"
    shop.clock.advance(30)
    shop.get("/")
    assert shop.get(f"/api/invoice/{invoice['id']}").json()["status"] == "pending"
    shop.zecd.transactions[0]["confirmations"] = 3
    assert status(shop, invoice)["status"] == "paid"


def test_block_time_before_expiry_counts_even_if_the_wallet_was_behind(shop):
    invoice = new_invoice(shop)
    shop.clock.advance(20)
    assert status(shop, invoice)["status"] == "expired"
    mined_at = int((shop.clock() - timedelta(minutes=10)).timestamp())
    shop.zecd.receive(invoice["address"], D(invoice["payment_zec"]), 3, time=mined_at)
    assert status(shop, invoice)["status"] == "paid"


def test_late_payment_is_shown_but_does_not_close_the_invoice(shop):
    invoice = new_invoice(shop)
    shop.clock.advance(16)
    shop.zecd.receive(invoice["address"], D(invoice["payment_zec"]), 5)
    payment = status(shop, invoice)
    assert payment["status"] == "expired" and D(payment["late"]) == D(invoice["payment_zec"])
    saved = shop.get(f"/api/invoice/{invoice['id']}").json()
    assert saved["status"] == "expired" and D(saved["late_zec"]) == D(invoice["payment_zec"])
    assert "late payment" in shop.get("/").text
    assert "Late payment:" in shop.get(f"/invoice/{invoice['id']}").text
    assert shop.get(f"/receipt/{invoice['id']}").status_code == 303


def test_expired_invoice_cannot_be_paid_in_demo_mode(shop, monkeypatch):
    monkeypatch.setattr(payments, "DEMO_MODE", True)
    monkeypatch.setattr(main, "DEMO_MODE", True)
    invoice = new_invoice(shop)
    shop.clock.advance(16)
    shop.post(f"/invoice/{invoice['id']}/pay")
    assert shop.get(f"/api/invoice/{invoice['id']}").json()["status"] == "pending"


def buy_pack(shop):
    location = shop.post("/ai-pack/buy").headers["location"]
    return shop.get("/api/invoice/" + location.split("/")[-1]).json()


def account():
    return asyncio.run(database.ai_account(main.AI_TRIAL_INVOICES))


def invoice_count(shop):
    return len(asyncio.run(database.list_invoices()))


def test_without_ai_invoices_the_merchant_enters_the_total(shop, monkeypatch):
    monkeypatch.setattr(main, "AI_TRIAL_INVOICES", 2)
    assert [new_invoice(shop)["ai_used"] for _ in range(2)] == [True, True]
    sale = {"description": "Americano 900, two cookies 300 each"}
    page = shop.post("/create", data=sale)
    assert page.status_code == 422 and 'name="total_kzt"' in page.text and sale["description"] in page.text
    assert invoice_count(shop) == 2

    location = shop.post("/create", data={**sale, "total_kzt": "1 500"}).headers["location"]
    invoice = shop.get("/api" + location).json()
    assert D(invoice["total_kzt"]) == 1500 and D(invoice["payment_zec"]) == D("0.015")
    assert not invoice["ai_used"] and "Created without AI" in shop.get(location).text
    assert shop.ai_calls == ["parse", "parse"]


@pytest.mark.parametrize("error, status", [(main.InvoiceParseError, 422), (main.AiUnavailable, 503)])
def test_ai_failure_creates_no_invoice(shop, monkeypatch, error, status):
    async def fail(_description):
        raise error("rejected")

    monkeypatch.setattr(main, "parse_invoice_description", fail)
    page = shop.post("/create", data={"description": "coffee 900 KZT"})
    assert page.status_code == status and 'name="total_kzt"' in page.text
    assert invoice_count(shop) == 0


def test_no_exchange_rate_creates_no_invoice(shop, monkeypatch):
    async def fail():
        raise main.RateUnavailable("offline")

    monkeypatch.setattr(main, "get_zec_kzt_rate", fail)
    assert shop.post("/create", data={"description": "coffee 900 KZT"}).status_code == 503
    assert shop.post("/ai-pack/buy").status_code == 503
    assert shop.get("/api/rate").status_code == 503
    assert shop.ai_calls == [] and invoice_count(shop) == 0


@pytest.mark.parametrize("bad", [
    {"merchant_name": "A" * 61}, {"merchant_name": "A" * 3000}, {"customer_name": "A" * 61},
    {"description": "   "}, {"description": "x" * 2001},
    {"total_kzt": "0"}, {"total_kzt": "-5"}, {"total_kzt": "NaN"}, {"total_kzt": "1e30"}, {"total_kzt": "1,500"},
])
def test_bad_input_is_refused_politely(shop, bad):
    assert shop.post("/create", data={"description": "coffee 900 KZT", **bad}).status_code == 400
    assert shop.ai_calls == [] and invoice_count(shop) == 0


@pytest.mark.parametrize("letter", ["A", "Ж", "☕", "😀", "&"])
def test_longest_allowed_name_fits_in_the_qr_code(shop, letter):
    # A real unified address is about 110 characters; shielded ones can reach 220.
    async def long_address(_wallet=None):
        return "utest1" + "q" * 214

    main_new_address, main._new_address = main._new_address, long_address
    try:
        response = shop.post("/create", data={"description": "coffee 900 KZT", "merchant_name": letter * 60})
    finally:
        main._new_address = main_new_address
    assert response.status_code == 303


def test_ai_pack_is_paid_to_zecpay_and_adds_ai_invoices(shop, monkeypatch):
    monkeypatch.setattr(main, "AI_TRIAL_INVOICES", 0)
    pack = buy_pack(shop)
    assert pack["kind"] == "ai_pack" and pack["address"].startswith("utest1zecpay")
    assert D(pack["payment_zec"]) == main.AI_PACK_PRICE_ZEC
    assert "to ZecPay's own wallet" in shop.get(f"/checkout/{pack['id']}").text

    # The same amount paid into the merchant's wallet buys nothing.
    shop.zecd.receive(pack["address"], D(pack["payment_zec"]), 5, wallet="merchant")
    assert status(shop, pack)["status"] == "waiting"

    shop.zecd.receive(pack["address"], D(pack["payment_zec"]), 3, wallet="zecpay")
    assert status(shop, pack)["status"] == "paid"
    assert (account().left, account().earned_zec) == (main.AI_PACK_INVOICES, main.AI_PACK_PRICE_ZEC)
    page = shop.get("/").text
    assert f"{main.AI_PACK_INVOICES}</span>" in page and "Testnet model" in page
    assert "No invoices yet" in page  # packs are not shop sales

    assert new_invoice(shop)["ai_used"] is True
    assert account().left == main.AI_PACK_INVOICES - 1


def test_receipt_is_written_by_ai_once(shop):
    invoice = new_invoice(shop)
    shop.zecd.receive(invoice["address"], D(invoice["payment_zec"]), 3)
    assert status(shop, invoice)["status"] == "paid"
    shop.get(f"/receipt/{invoice['id']}")
    assert "Thank you" in shop.get(f"/receipt/{invoice['id']}").text
    assert shop.ai_calls.count("receipt") == 1


def test_ai_spending_is_recorded(shop):
    for listener in main.overpay_client.charge_listeners:
        asyncio.run(listener(1.5))
    assert (account().spent_cents, account().ai_orders) == (1.5, 1)
    assert "$0.0150" in shop.get("/").text


def test_no_service_fee(shop):
    invoice = new_invoice(shop)
    assert D(invoice["payment_zec"]) == D(invoice["total_zec"]) == D("0.01")
    for page in (f"/invoice/{invoice['id']}", f"/checkout/{invoice['id']}"):
        assert "service fee" not in shop.get(page).text.lower()


def check(shop, invoice):
    shop.get("/")
    return payments.reconcile(asyncio.run(database.get_invoice(invoice["id"])))


@pytest.mark.parametrize("in_time, late, outcome, to_settle", [
    ([], [], "expired", "0"),
    (["0.004"], [], "underpaid", "0.004"),
    (["0.01"], [], "paid", "0"),
    (["0.004", "0.006"], [], "paid", "0"),
    (["0.015"], [], "overpaid", "0.005"),
    (["0.01"], ["0.01"], "overpaid", "0.01"),
    ([], ["0.01"], "late", "0.01"),
    (["0.004"], ["0.006"], "late", "0.01"),
])
def test_reconcile_closed_invoice(shop, in_time, late, outcome, to_settle):
    invoice = new_invoice(shop)  # 1000 KZT at 100000 KZT per ZEC
    assert D(invoice["payment_zec"]) == D("0.01")
    for amount in in_time:
        shop.zecd.receive(invoice["address"], D(amount), 3)
    shop.get("/")
    shop.clock.advance(16)
    for amount in late:
        shop.zecd.receive(invoice["address"], D(amount), 3)
    result = check(shop, invoice)
    received, after = sum(map(D, in_time), D(0)), sum(map(D, late), D(0))
    assert (result.outcome, result.received, result.late) == (outcome, received, after)
    assert result.difference == received + after - D("0.01")
    assert result.to_settle == D(to_settle) and result.closed
    assert result.txids == [f"tx{i}" for i in range(len(in_time + late))]


def test_reconcile_open_invoice(shop):
    invoice = new_invoice(shop)
    assert check(shop, invoice).outcome == "waiting"
    shop.zecd.receive(invoice["address"], D("0.004"), 3)
    result = check(shop, invoice)
    assert (result.outcome, result.closed, result.to_settle) == ("underpaid", False, 0)
    shop.zecd.receive(invoice["address"], D("0.006"), 0)
    assert check(shop, invoice).outcome == "confirming"


def test_second_payment_after_paid_is_seen_and_both_are_on_the_receipt(shop):
    invoice = new_invoice(shop)
    shop.zecd.receive(invoice["address"], D("0.01"), 3)
    assert check(shop, invoice).outcome == "paid"
    paid_at = shop.get(f"/api/invoice/{invoice['id']}").json()["paid_at"]
    shop.zecd.receive(invoice["address"], D("0.01"), 0)
    assert check(shop, invoice).outcome == "overpaid"
    saved = shop.get(f"/api/invoice/{invoice['id']}").json()
    assert (saved["status"], saved["paid_at"], saved["txid"]) == ("paid", paid_at, "tx0")
    receipt = shop.get(f"/receipt/{invoice['id']}").text
    assert "tx0" in receipt and "tx1" in receipt and "more than the invoice" in receipt

    shop.zecd.transactions[1]["confirmations"] = -1  # it never made it into a block
    assert check(shop, invoice).outcome == "paid"


def test_confirmed_money_survives_a_wallet_that_is_still_syncing(shop):
    invoice = new_invoice(shop)
    shop.zecd.receive(invoice["address"], D("0.012"), 3)
    check(shop, invoice)
    shop.zecd.transactions.clear()
    assert check(shop, invoice).received == D("0.012")


def test_old_database_gets_exact_payments_from_the_wallet(shop):
    """A database from before single payments were stored."""
    paid, late = new_invoice(shop), new_invoice(shop)
    with sqlite3.connect(database.DATABASE_PATH) as db:
        db.execute("UPDATE invoices SET status='paid', txid='tx1' WHERE id=?", (paid["id"],))
        db.execute("UPDATE invoices SET status='expired', late_zec='0.007' WHERE id=?", (late["id"],))
        db.execute("ALTER TABLE invoices DROP COLUMN payments_json")
        db.execute("ALTER TABLE invoices DROP COLUMN received_zec")
    asyncio.run(database.init_db())
    kept = payments.reconcile(asyncio.run(database.get_invoice(paid["id"])))
    assert (kept.outcome, kept.received, kept.txids) == ("paid", D("0.01"), ["tx1"])

    shop.zecd.receive(paid["address"], D("0.004"), 9)
    shop.zecd.receive(paid["address"], D("0.006"), 9)
    shop.zecd.receive(late["address"], D("0.004"), 9)
    shop.get("/")
    shop.clock.advance(16)
    shop.zecd.receive(late["address"], D("0.003"), 9)
    assert check(shop, paid).txids == ["tx0", "tx1"]
    fixed = check(shop, late)
    assert (fixed.outcome, fixed.received, fixed.late) == ("late", D("0.004"), D("0.003"))


def test_simulated_payment_reconciles_as_simulated(shop, monkeypatch):
    monkeypatch.setattr(main, "DEMO_MODE", True)
    monkeypatch.setattr(payments, "DEMO_MODE", True)
    invoice = new_invoice(shop)
    shop.post(f"/invoice/{invoice['id']}/pay")
    result = check(shop, invoice)
    assert (result.outcome, result.simulated, result.txids, result.to_settle) == ("paid", True, [], 0)
