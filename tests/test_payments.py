"""Payment detection: an invoice is paid only when the wallet says so."""

import asyncio
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app import database, main, payments, zecd_client
from app.models import LineItem
from app.zcash_utils import encode_memo_base64, generate_invoice_memo, validate_zcash_address

D = Decimal


def pay(amount, confirmations, address="utest1a", txid="tx"):
    return zecd_client.Payment(address, txid, D(amount), confirmations)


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


class FakeZecd:
    """Answers RPC calls in the format documented at https://zecd.org/rpc/."""

    def __init__(self):
        self.chain, self.transactions, self.issued, self.down = "test", [], 0, False

    async def rpc(self, method, *params):
        if self.down:
            raise zecd_client.WalletError("offline")
        if method == "getblockchaininfo":
            return {"chain": self.chain}
        if method == "getnewaddress":
            self.issued += 1
            return f"utest1address{self.issued}"
        _, count, skip = params
        return self.transactions[skip:skip + count]

    def receive(self, address, amount, confirmations, category="receive"):
        self.transactions.append({"category": category, "address": address, "amount": amount,
                                  "confirmations": confirmations, "txid": f"tx{len(self.transactions)}"})


@pytest.fixture
def shop(monkeypatch, tmp_path):
    zecd = FakeZecd()
    monkeypatch.setattr(database, "DATABASE_PATH", str(tmp_path / "test.db"))
    monkeypatch.setattr(zecd_client, "_rpc", zecd.rpc)
    monkeypatch.setattr(payments, "DEMO_MODE", False)
    monkeypatch.setattr(main, "DEMO_MODE", False)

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
        client.zecd = zecd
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
