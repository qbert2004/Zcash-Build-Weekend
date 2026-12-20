"""The sales report: totals, periods, problems first, and a safe CSV."""

import asyncio
import csv
import io
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app import main, payments, report
from tests.test_payments import new_invoice, shop  # noqa: F401 (shop is a fixture)

D = Decimal


def build(shop, period="all"):
    shop.get("/")
    return asyncio.run(report.build(period))


def sell(shop, amount="0.01", **form):
    response = shop.post("/create", data={"description": "coffee", "total_kzt": "1000", **form})
    invoice = shop.get("/api/invoice/" + response.headers["location"].split("/")[-1]).json()
    if D(amount):
        shop.zecd.receive(invoice["address"], D(amount), 3)
        shop.get("/")
    return invoice


def test_totals_and_problems_first(shop):
    under, over, paid = sell(shop, "0.004"), sell(shop, "0.015"), sell(shop)
    shop.clock.advance(16)
    nothing = sell(shop, "0")
    result = build(shop)
    assert [row.invoice.id for row in result.rows][2:] in (
        [nothing["id"], paid["id"]], [paid["id"], nothing["id"]])
    assert {row.invoice.id for row in result.problems} == {under["id"], over["id"]}
    assert (result.sales_kzt, result.sales_zec, result.to_settle) == (D("2000"), D("0.02"), D("0.009"))


def test_ai_packs_are_not_sales(shop):
    pack = shop.post("/ai-pack/buy").headers["location"].split("/")[-1]
    invoice = shop.get(f"/api/invoice/{pack}").json()
    shop.zecd.receive(invoice["address"], D("0.01"), 3, wallet="zecpay")
    assert build(shop).rows == []
    assert pack not in shop.get("/report.csv?period=all").text


def test_simulated_payments_are_marked_and_not_counted(shop, monkeypatch):
    monkeypatch.setattr(main, "DEMO_MODE", True)
    monkeypatch.setattr(payments, "DEMO_MODE", True)
    invoice = new_invoice(shop)
    shop.post(f"/invoice/{invoice['id']}/pay")
    result = build(shop)
    assert result.sales_kzt == 0 and len(result.simulated) == 1
    assert "simulated" in shop.get("/report").text
    assert list(csv.DictReader(io.StringIO(shop.get("/report.csv").text.lstrip("\ufeff"))))[0]["simulated"] == "yes"


@pytest.mark.parametrize("period, start", [
    ("today", "2026-12-20T00:00+05:00"), ("7", "2026-12-14T00:00+05:00"),
    ("30", "2026-11-21T00:00+05:00"), ("all", None),
])
def test_periods_start_at_midnight_in_kazakhstan(monkeypatch, period, start):
    # 19:30 UTC on the 19th is already the 20th in Kazakhstan
    monkeypatch.setattr(payments, "now", lambda: datetime(2026, 12, 19, 19, 30, tzinfo=timezone.utc))
    assert report.period_start(period) == (datetime.fromisoformat(start) if start else None)


def test_old_problem_is_mentioned_in_todays_report(shop):
    sell(shop, "0.004")
    shop.clock.advance(60 * 24 * 3)
    result = build(shop, "today")
    assert result.rows == [] and result.older_problems == 1
    assert len(build(shop, "7").rows) == 1
    assert "need attention" in shop.get("/report").text


@pytest.mark.parametrize("name", ['=HYPERLINK("x")', "+1", "-1", "@SUM(A1)", "  =1", "\t=1"])
def test_csv_cannot_carry_a_formula(shop, name):
    invoice = sell(shop, merchant_name=name)
    text = shop.get("/report.csv?period=all").content.decode("utf-8")
    assert text.startswith("\ufeff")
    [row] = csv.DictReader(io.StringIO(text[1:]))
    assert row["merchant"].startswith("'")
    assert row["invoice"] == invoice["id"] and row["transactions"] == "tx0"


def test_csv_for_excel_uses_semicolons_and_decimal_commas(shop):
    sell(shop, "0.004", merchant_name="Кофейня")
    shop.clock.advance(16)
    [row] = csv.DictReader(io.StringIO(shop.get("/report.csv?period=all&excel=1").text.lstrip("\ufeff")), delimiter=";")
    assert (row["merchant"], row["total_kzt"], row["difference_zec"]) == ("Кофейня", "1000,00", "-0,00600000")


def test_wallet_outage_is_said_in_the_report(shop):
    sell(shop)
    shop.zecd.down = True
    page = shop.get("/report")
    assert page.status_code == 200 and "May be out of date" in page.text and "1000.00" in page.text
    assert "may-be-out-of-date" in shop.get("/report.csv").headers["content-disposition"]


def test_unknown_period_falls_back_to_today(shop):
    assert shop.get("/report?period=../x").status_code == 200
