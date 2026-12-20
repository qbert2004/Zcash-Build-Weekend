"""Refunds: never more than received, never twice, and confirmed only by the wallet."""

import asyncio
import csv
import io
from decimal import Decimal

import pytest

from app import database, refunds, report, zecd_client
from app.zcash_utils import encode_memo_base64
from tests.test_payments import shop  # noqa: F401 (a fixture)

D = Decimal
CUSTOMER = "utest1customer"


@pytest.fixture
def till(shop, monkeypatch):  # noqa: F811
    """The shop, with a wallet that can also judge addresses."""
    ask = shop.zecd.rpc

    async def rpc(method, *params, wallet=""):
        if method == "validateaddress" and not shop.zecd.down:
            kind = {"utest": ["orchard"], "tmabc": ["transparent"]}.get(params[0][:5])
            return {"isvalid": bool(kind), "receiver_types": kind}
        if method == "getaddressinfo":
            return {"ismine": params[0].startswith("utest1merchant")}
        return await ask(method, *params, wallet=wallet)


    monkeypatch.setattr(zecd_client, "_rpc", rpc)
    return shop


def invoice_of(till, invoice_id):
    return asyncio.run(database.get_invoice(invoice_id))


def made(till, invoice_id):
    till.get("/")
    return asyncio.run(database.list_refunds(invoice_id))


def sell(till, *amounts, address=CUSTOMER, minutes=0):
    """A 0.01 ZEC sale, paid with these amounts. Returns its id."""
    response = till.post("/create", data={"description": "coffee", "total_kzt": "1000"})
    invoice_id = response.headers["location"].split("/")[-1]
    if address:
        assert set_address(till, invoice_id, address).status_code == 303
    till.clock.advance(minutes)
    for amount in amounts:
        till.zecd.receive(invoice_of(till, invoice_id).address, D(amount), 3)
    till.get("/")
    return invoice_id


def set_address(till, invoice_id, address, **form):
    return till.post(f"/invoice/{invoice_id}/refund-address", data={"address": address, **form})


def prepare(till, invoice_id, amount):
    return till.post(f"/invoice/{invoice_id}/refund", data={"amount": amount})


def send(till, refund, confirmations=3, amount=None, with_memo=True, address=None):
    """The shop pays a refund from its spending wallet; the watch-only wallet sees it."""
    ledger = till.zecd.transactions
    ledger.append({
        "category": "send", "address": address or refund.address, "amount": -(D(amount) if amount else refund.amount_zec),
        "confirmations": confirmations, "txid": f"tx{len(ledger)}", "time": int(till.clock().timestamp()),
        "memoStr": refunds.memo(refund) if with_memo else None,
    })
    return ledger[-1]


def row(invoice_id):
    return next(r for r in asyncio.run(report.build("all")).rows if r.invoice.id == invoice_id)


def test_refund_of_an_overpayment_from_start_to_report(till):
    invoice_id = sell(till, "0.015")
    page = till.get(f"/invoice/{invoice_id}").text
    assert 'value="0.00500000"' in page  # only the extra money is suggested
    assert prepare(till, invoice_id, "0.005").status_code == 303
    [refund] = made(till, invoice_id)
    page = till.get(f"/invoice/{invoice_id}").text
    assert f"zcash:{CUSTOMER}?amount=0.00500000&amp;memo={encode_memo_base64(refunds.memo(refund))}" in page
    assert "not paid yet" in page and row(invoice_id).to_settle == D("0.005")

    payment = send(till, refund, confirmations=1)
    assert made(till, invoice_id)[0].status == "sent"
    payment["confirmations"] = 3
    [refund] = made(till, invoice_id)
    assert (refund.status, refund.txids) == ("confirmed", [payment["txid"]])
    assert "confirmed by the wallet" in till.get(f"/invoice/{invoice_id}").text
    receipt = till.get(f"/receipt/{invoice_id}").text
    assert payment["txid"] in receipt and "Ask the shop to return it" not in receipt

    line = row(invoice_id)
    assert (line.refunded, line.to_settle, line.net_kzt) == (D("0.005"), 0, D("1000"))  # the sale stays


def test_refunded_sale_reduces_net_sales(till):
    invoice_id = sell(till, "0.01")
    prepare(till, invoice_id, "0.0025")
    send(till, made(till, invoice_id)[0])
    made(till, invoice_id)
    assert row(invoice_id).net_kzt == D("750")
    assert "750.00 ₸ after refunds" in till.get("/report").text


@pytest.mark.parametrize("amounts, minutes", [(["0.004"], 0), (["0.01"], 16)])
def test_underpaid_and_late_money_can_be_returned_after_expiry(till, amounts, minutes):
    invoice_id = sell(till, *amounts, minutes=minutes)
    till.clock.advance(16)
    till.get("/")
    assert prepare(till, invoice_id, amounts[0]).status_code == 303
    assert CUSTOMER in till.get(f"/invoice/{invoice_id}").text


def test_never_more_than_received_and_never_twice(till):
    invoice_id = sell(till, "0.015")
    assert "At most 0.01500000" in prepare(till, invoice_id, "0.01500001").text
    assert prepare(till, invoice_id, "0.01").status_code == 303
    assert prepare(till, invoice_id, "0.01").status_code == 400  # a second click
    assert prepare(till, invoice_id, "0.005").status_code == 303
    assert prepare(till, invoice_id, "0.00000001").status_code == 400
    assert len(made(till, invoice_id)) == 2


def test_refund_paid_twice_is_shown(till):
    invoice_id = sell(till, "0.01")
    prepare(till, invoice_id, "0.01")
    [refund] = made(till, invoice_id)
    send(till, refund), send(till, refund)
    assert made(till, invoice_id)[0].amount_zec == D("0.02")
    assert "Refunded 0.01000000 ZEC more than was received" in till.get(f"/invoice/{invoice_id}").text
    # The shop closes its day with the report, so it must not look like an ordinary paid sale there.
    today = asyncio.run(report.build("today"))
    assert [r.invoice.id for r in today.problems] == [invoice_id] and today.over_refunded == D("0.01")
    assert "refunded too much" in till.get("/report").text
    [line] = csv.DictReader(io.StringIO(report.to_csv(today).lstrip("\ufeff")))
    assert line["over_refunded_zec"] == "0.01000000" and line["transactions"]


def test_exact_refund_is_not_a_problem(till):
    invoice_id = sell(till, "0.01")
    prepare(till, invoice_id, "0.01")
    send(till, made(till, invoice_id)[0])
    made(till, invoice_id)
    assert not row(invoice_id).is_problem and "refunded too much" not in till.get("/report").text


@pytest.mark.parametrize("amount", ["", "0", "-1", "NaN", "Infinity", "1e-9", "0.000000001", "1e99", "abc", "0,01"])
def test_bad_amounts_are_refused(till, amount):
    invoice_id = sell(till, "0.01")
    assert prepare(till, invoice_id, amount).status_code == 400
    assert made(till, invoice_id) == []


def test_open_unconfirmed_and_pack_invoices_cannot_be_refunded(till):
    assert prepare(till, sell(till, "0.004"), "0.001").status_code == 400  # can still be paid in full
    unconfirmed = sell(till)
    till.clock.advance(16)
    till.zecd.receive(invoice_of(till, unconfirmed).address, D("0.01"), 0)
    assert prepare(till, unconfirmed, "0.01").status_code == 400
    pack = till.post("/ai-pack/buy").headers["location"].split("/")[-1]
    assert set_address(till, pack, CUSTOMER).status_code == 400
    assert prepare(till, "NOPE", "1").status_code == 404


@pytest.mark.parametrize("address", ["", "hello", "tmabc", "u1mainnet", "utest1merchant1", "utest1" + "x" * 700])
def test_refund_address_is_checked(till, address):
    invoice_id = sell(till, address=None)
    assert set_address(till, invoice_id, address).status_code == 400
    assert invoice_of(till, invoice_id).refund_address is None


def test_refund_address_is_fixed_once_money_arrives(till):
    invoice_id = sell(till)
    assert set_address(till, invoice_id, "utest1other").status_code == 303  # still free to change
    till.zecd.receive(invoice_of(till, invoice_id).address, D("0.01"), 0)
    # No page noticed the payment yet, so this asks the wallet first.
    assert set_address(till, invoice_id, "utest1thief").status_code == 400
    till.zecd.transactions[-1]["confirmations"] = 3
    till.get("/")
    assert set_address(till, invoice_id, "utest1thief").status_code == 400
    assert invoice_of(till, invoice_id).refund_address == "utest1other"


def test_shop_can_add_an_address_the_customer_forgot(till):
    invoice_id = sell(till, "0.015", address=None)
    assert "left no refund address" in till.get(f"/invoice/{invoice_id}").text
    assert prepare(till, invoice_id, "0.005").status_code == 400
    saved = set_address(till, invoice_id, CUSTOMER, page="invoice")
    assert saved.headers["location"] == f"/invoice/{invoice_id}"
    assert set_address(till, invoice_id, "utest1thief").status_code == 400
    assert prepare(till, invoice_id, "0.005").status_code == 303


def test_cancelled_refund_frees_the_money_but_is_found_if_paid_anyway(till):
    invoice_id = sell(till, "0.01")
    prepare(till, invoice_id, "0.01")
    [refund] = made(till, invoice_id)
    assert till.post(f"/invoice/OTHER/refund/{refund.id}/cancel").status_code == 400
    assert till.post(f"/invoice/{invoice_id}/refund/{refund.id}/cancel").status_code == 303
    assert made(till, invoice_id)[0].status == "cancelled"
    send(till, refund)
    assert made(till, invoice_id)[0].status == "confirmed"
    assert prepare(till, invoice_id, "0.01").status_code == 400


def test_refund_paid_a_moment_ago_cannot_be_cancelled(till):
    invoice_id = sell(till, "0.01")
    prepare(till, invoice_id, "0.01")
    [refund] = made(till, invoice_id)
    send(till, refund, confirmations=0)
    assert till.post(f"/invoice/{invoice_id}/refund/{refund.id}/cancel").status_code == 400


def test_wallet_without_memos_is_matched_by_address_and_amount_once(till):
    invoice_id = sell(till, "0.01")
    prepare(till, invoice_id, "0.005"), prepare(till, invoice_id, "0.005")
    first, second = made(till, invoice_id)
    send(till, first, with_memo=False, address="utest1someoneelse")
    send(till, first, with_memo=False, amount="0.004")
    assert {r.status for r in made(till, invoice_id)} == {"prepared"}
    send(till, first, with_memo=False)
    for _ in range(2):  # a second look must not give the same payment to the other refund
        assert [r.status for r in made(till, invoice_id)] == ["confirmed", "prepared"]


def test_sent_refund_is_payable_again_only_if_the_wallet_says_it_expired(till):
    invoice_id = sell(till, "0.01")
    prepare(till, invoice_id, "0.01")
    payment = send(till, made(till, invoice_id)[0], confirmations=0)
    assert made(till, invoice_id)[0].status == "sent"
    till.zecd.transactions.remove(payment)  # the wallet is syncing: not proof that nothing was sent
    assert made(till, invoice_id)[0].status == "sent"
    till.zecd.transactions.append({**payment, "confirmations": -1})
    assert made(till, invoice_id)[0].status == "prepared"


def test_wallet_outage_prepares_nothing(till):
    invoice_id = sell(till, "0.01")
    till.zecd.down = True
    assert prepare(till, invoice_id, "0.01").status_code == 503
    till.zecd.down = False
    assert made(till, invoice_id) == []
