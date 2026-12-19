"""Payment detection: an invoice is paid only when the wallet says so."""

import asyncio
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
        self.chain, self.transactions, self.issued, self.down = "test", [], 0, False
        self.can_spend, self.wallets_used = False, set()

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
            return f"utest1address{self.issued}"
        _, count, skip = params
        return self.transactions[skip:skip + count]

    def receive(self, address, amount, confirmations, category="receive", time=0):
        self.transactions.append({"category": category, "address": address, "amount": amount,
                                  "confirmations": confirmations, "txid": f"tx{len(self.transactions)}",
                                  "time": time})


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

    async def parse(_description):
        return [LineItem(description="Coffee", quantity=1, unit_price_kzt=D("1000"))], 0

    async def rate():
        return D("100000")

    async def receipt_text(**_):
        return "Thank you"

    monkeypatch.setattr(main, "parse_invoice_description", parse)
    monkeypatch.setattr(main, "get_zec_kzt_rate", rate)
    monkeypatch.setattr(main, "generate_receipt_text", receipt_text)
    with TestClient(main.app, follow_redirects=False) as client:
        client.zecd, client.clock = zecd, clock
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
    assert shop.zecd.wallets_used == {"merchant"}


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
