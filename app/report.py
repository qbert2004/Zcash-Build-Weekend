"""Sales report and reconciliation: what was sold, and which payments do not match.

KZT amounts use the rate each invoice held, not today's rate. This helps a shop close its day;
it is not a tax document.
"""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app import database as db
from app import payments, refunds
from app.models import InvoiceData, Refund
from app.payments import ZERO, Reconciliation

KAZAKHSTAN = timezone(timedelta(hours=5))
PERIODS = {"today": "Today", "7": "7 days", "30": "30 days", "all": "All time"}


@dataclass(frozen=True)
class Row:
    invoice: InvoiceData
    check: Reconciliation
    refunded: Decimal = ZERO  # sent back by the shop, seen by its wallet

    @property
    def outcome(self) -> str:
        return self.check.outcome

    @property
    def at(self) -> datetime:
        """A sale belongs to the day it was paid, any other invoice to the day it was made."""
        invoice = self.invoice
        return datetime.fromisoformat(invoice.paid_at or invoice.created_at).astimezone(KAZAKHSTAN)

    @property
    def is_sale(self) -> bool:
        return self.check.outcome in ("paid", "overpaid")

    @property
    def to_settle(self) -> Decimal:
        return max(ZERO, self.check.to_settle - self.refunded)

    @property
    def over_refunded(self) -> Decimal:
        """Sent back beyond what arrived, for example when the shop paid one refund twice."""
        return max(ZERO, self.refunded - refunds.confirmed_money(self.invoice))

    @property
    def is_problem(self) -> bool:
        return self.to_settle > 0 or self.over_refunded > 0

    @property
    def net_kzt(self) -> Decimal:
        """The sale without what was refunded from it. Returning extra money does not reduce it."""
        returned = max(ZERO, self.refunded - self.check.to_settle)
        kept = max(ZERO, 1 - returned / self.check.due)
        return (self.invoice.total_kzt * kept).quantize(Decimal("0.01"))


def make_rows(invoices: list[InvoiceData], made: list[Refund]) -> list[Row]:
    by_invoice: dict[str, list[Refund]] = {}
    for refund in made:
        by_invoice.setdefault(refund.invoice_id, []).append(refund)
    return [Row(invoice, payments.reconcile(invoice),
                refunds.total(by_invoice.get(invoice.id, []), "sent", "confirmed"))
            for invoice in invoices]


@dataclass(frozen=True)
class Report:
    period: str
    rows: list[Row]
    older_problems: int  # invoices outside the period that still need attention

    @property
    def sales(self) -> list[Row]:
        return [row for row in self.rows if row.is_sale and not row.check.simulated]

    @property
    def simulated(self) -> list[Row]:
        return [row for row in self.rows if row.check.simulated]

    @property
    def problems(self) -> list[Row]:
        return [row for row in self.rows if row.is_problem]

    @property
    def sales_kzt(self) -> Decimal:
        return sum((row.invoice.total_kzt for row in self.sales), ZERO)

    @property
    def net_kzt(self) -> Decimal:
        return sum((row.net_kzt for row in self.sales), ZERO)

    @property
    def refunded(self) -> Decimal:
        return sum((row.refunded for row in self.rows), ZERO)

    @property
    def sales_zec(self) -> Decimal:
        return sum((row.check.due for row in self.sales), ZERO)

    @property
    def over_refunded(self) -> Decimal:
        return sum((row.over_refunded for row in self.rows), ZERO)

    @property
    def to_settle(self) -> Decimal:
        return sum((row.to_settle for row in self.rows), ZERO)


def period_start(period: str) -> datetime | None:
    """Midnight in Kazakhstan at the start of the period; today counts as the first day."""
    if period == "all":
        return None
    midnight = payments.now().astimezone(KAZAKHSTAN).replace(hour=0, minute=0, second=0, microsecond=0)
    return midnight - timedelta(days=0 if period == "today" else int(period) - 1)


async def build(period: str) -> Report:
    """Uses what is already recorded. AI packs are ZecPay's income, not the shop's sales."""
    start = period_start(period)
    every = make_rows([i for i in await db.all_invoices() if i.kind == "sale"], await db.list_refunds())
    rows = [row for row in every if start is None or row.at >= start]
    rows.sort(key=lambda row: row.at, reverse=True)
    rows.sort(key=lambda row: not row.is_problem)  # problems first, newest on top of each part
    return Report(period, rows, sum(row.is_problem for row in every) - sum(row.is_problem for row in rows))


def _text(value: str) -> str:
    """A spreadsheet runs a cell starting with one of these as a formula."""
    return f"'{value}" if value.lstrip()[:1] in ("=", "+", "-", "@") or value[:1] in ("\t", "\r", "\n") else value


def to_csv(report: Report, excel: bool = False) -> str:
    """UTF-8 with a byte order mark. `excel` uses ; and decimal commas, as Excel expects in Kazakhstan."""
    def number(value: Decimal, places: int = 8) -> str:
        text = f"{value:.{places}f}"
        return text.replace(".", ",") if excel else text

    out = io.StringIO()
    writer = csv.writer(out, delimiter=";" if excel else ",")
    writer.writerow(["date_utc+5", "invoice", "merchant", "items", "result", "simulated", "total_kzt", "kzt_per_zec",
                     "due_zec", "received_in_time_zec", "received_late_zec", "difference_zec", "refunded_zec", "to_settle_zec",
                     "over_refunded_zec", "transactions"])
    for row in report.rows:
        invoice, check = row.invoice, row.check
        writer.writerow([
            f"{row.at:%Y-%m-%d %H:%M}", invoice.id, _text(invoice.merchant_name),
            _text("; ".join(f"{item.description} x{item.quantity}" for item in invoice.items)),
            check.outcome, "yes" if check.simulated else "no",
            number(invoice.total_kzt, 2), number(invoice.zec_kzt_rate, 2),
            number(check.due), number(check.received), number(check.late), number(check.difference),
            number(row.refunded), number(row.to_settle), number(row.over_refunded),
            " ".join(check.txids),
        ])
    return "\ufeff" + out.getvalue()
