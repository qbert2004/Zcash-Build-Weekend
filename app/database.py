"""SQLite database for invoices."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import aiosqlite

from app.config import DATABASE_PATH, INVOICE_TTL_MINUTES, ZEC_MIN_CONFIRMATIONS
from app.models import InvoiceData, InvoiceStatus, LineItem, ReceivedPayment, Refund

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS invoices (
    id TEXT PRIMARY KEY,
    merchant_name TEXT NOT NULL,
    customer_name TEXT,
    items_json TEXT NOT NULL,
    total_kzt TEXT NOT NULL,
    total_zec TEXT NOT NULL,
    zec_kzt_rate TEXT NOT NULL,
    service_fee_zec TEXT NOT NULL,
    payment_zec TEXT NOT NULL,
    payment_uri TEXT NOT NULL,
    qr_code TEXT NOT NULL,
    memo TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    paid_at TEXT,
    ai_cost_cents REAL DEFAULT 0,
    address TEXT NOT NULL DEFAULT '',
    txid TEXT,
    expires_at TEXT,
    late_zec TEXT NOT NULL DEFAULT '0'
)
"""

# When the app first saw each payment, so a payment seen before the invoice expired still
# counts if it confirms later. zecd forgets mempool times when it restarts, and replaces them
# with the block time once a transaction is mined.
_CREATE_SIGHTINGS = """
CREATE TABLE IF NOT EXISTS sightings (
    address TEXT NOT NULL,
    txid TEXT NOT NULL,
    seen_at TEXT NOT NULL,
    PRIMARY KEY (address, txid)
)
"""

# Columns added after the first release, for databases created before them.
_NEW_COLUMNS = {
    "address": "TEXT NOT NULL DEFAULT ''",
    "txid": "TEXT",
    "expires_at": "TEXT",
    "late_zec": "TEXT NOT NULL DEFAULT '0'",
    "kind": "TEXT NOT NULL DEFAULT 'sale'",
    "ai_used": "INTEGER NOT NULL DEFAULT 0",
    "pack_invoices": "INTEGER NOT NULL DEFAULT 0",
    "receipt_text": "TEXT",
    "received_zec": "TEXT NOT NULL DEFAULT '0'",
    "payments_json": "TEXT NOT NULL DEFAULT '[]'",
    "refund_address": "TEXT",
}

_CREATE_REFUNDS = """
CREATE TABLE IF NOT EXISTS refunds (
    id TEXT PRIMARY KEY,
    invoice_id TEXT NOT NULL,
    address TEXT NOT NULL,
    amount_zec TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL,
    txids TEXT NOT NULL DEFAULT ''
)
"""

# Invoices paid before single payments were stored: keep what is known. The wallet replaces this
# with the exact payments when it is next asked. For old expired invoices late_zec may also hold
# money that came in time; the wallet sorts that out the same way.
_BACKFILL_PAYMENTS = """
UPDATE invoices SET received_zec = payment_zec, payments_json = json_array(json_object(
    'txid', txid, 'amount', payment_zec, 'confirmations', ?, 'late', json('false')))
WHERE status = 'paid' AND txid IS NOT NULL
"""

# What every finished Overpay order cost, in US cents as Overpay reports it.
_CREATE_AI_SPEND = """
CREATE TABLE IF NOT EXISTS ai_spend (
    at TEXT NOT NULL,
    cents REAL NOT NULL
)
"""


@dataclass(frozen=True)
class AiAccount:
    trial: int
    bought: int  # AI invoices from paid packs
    used: int  # invoices parsed by AI
    earned_zec: Decimal  # paid to ZecPay for packs
    spent_cents: float  # paid to Overpay for AI
    ai_orders: int

    @property
    def left(self) -> int:
        return max(0, self.trial + self.bought - self.used)


async def init_db() -> None:
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute(_CREATE_TABLE)
        await db.execute(_CREATE_SIGHTINGS)
        await db.execute(_CREATE_AI_SPEND)
        await db.execute(_CREATE_REFUNDS)
        columns = {row[1] for row in await db.execute_fetchall("PRAGMA table_info(invoices)")}
        for name, definition in _NEW_COLUMNS.items():
            if name not in columns:
                await db.execute(f"ALTER TABLE invoices ADD COLUMN {name} {definition}")
        if "payments_json" not in columns:
            await db.execute(_BACKFILL_PAYMENTS, (ZEC_MIN_CONFIRMATIONS,))
        await db.commit()


async def save_invoice(invoice: InvoiceData) -> None:
    items_json = json.dumps(
        [{"description": i.description, "quantity": i.quantity, "unit_price_kzt": str(i.unit_price_kzt)} for i in invoice.items]
    )
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute(
            """INSERT INTO invoices
               (id, merchant_name, customer_name, items_json, total_kzt, total_zec,
                zec_kzt_rate, service_fee_zec, payment_zec, payment_uri, qr_code,
                memo, status, created_at, ai_cost_cents, address, expires_at,
                kind, ai_used, pack_invoices)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                invoice.id, invoice.merchant_name, invoice.customer_name,
                items_json, str(invoice.total_kzt), str(invoice.total_zec),
                # service_fee_zec: the old 0.5% fee, no longer charged
                str(invoice.zec_kzt_rate), "0",
                str(invoice.payment_zec), invoice.payment_uri, invoice.qr_code,
                invoice.memo, invoice.status.value, invoice.created_at,
                invoice.ai_cost_cents, invoice.address, invoice.expires_at,
                invoice.kind, int(invoice.ai_used), invoice.pack_invoices,
            ),
        )
        await db.commit()


async def get_invoice(invoice_id: str) -> InvoiceData | None:
    async with aiosqlite.connect(DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute("SELECT * FROM invoices WHERE id = ?", (invoice_id,))
        row = await cursor.fetchone()
        if not row:
            return None
        return _row_to_invoice(row)


async def list_invoices(kind: str = "sale", limit: int = 50) -> list[InvoiceData]:
    return await _select("WHERE kind = ? ORDER BY created_at DESC LIMIT ?", (kind, limit))


async def all_invoices() -> list[InvoiceData]:
    """Every invoice that can receive money. A paid one can still get a second payment."""
    return await _select("WHERE status != ?", (InvoiceStatus.CANCELLED.value,))


async def _select(where: str, values: tuple) -> list[InvoiceData]:
    async with aiosqlite.connect(DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row
        rows = await db.execute_fetchall(f"SELECT * FROM invoices {where}", values)
        return [_row_to_invoice(row) for row in rows]


async def mark_paid(invoice_id: str, txid: str | None) -> None:
    """Mark the invoice paid once. Later calls keep the original time and txid."""
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute(
            "UPDATE invoices SET status = ?, paid_at = ?, txid = ? WHERE id = ? AND status IN (?, ?)",
            (InvoiceStatus.PAID.value, datetime.now(timezone.utc).isoformat(), txid,
             invoice_id, InvoiceStatus.PENDING.value, InvoiceStatus.EXPIRED.value),
        )
        await db.commit()


async def set_unpaid_status(invoice_id: str, status: InvoiceStatus) -> None:
    """Move an unpaid invoice between pending and expired. A paid invoice never changes."""
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute(
            "UPDATE invoices SET status = ? WHERE id = ? AND status IN (?, ?)",
            (status.value, invoice_id, InvoiceStatus.PENDING.value, InvoiceStatus.EXPIRED.value),
        )
        await db.commit()


async def save_payments(invoice_id: str, received: list[ReceivedPayment]) -> None:
    """Store every payment to the invoice, with money that came in time and late kept apart."""
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute(
            "UPDATE invoices SET received_zec = ?, late_zec = ?, payments_json = ? WHERE id = ?",
            (str(sum((p.amount for p in received if not p.late), Decimal("0"))),
             str(sum((p.amount for p in received if p.late), Decimal("0"))),
             json.dumps([p.model_dump(mode="json") for p in received]), invoice_id),
        )
        await db.commit()


async def record_sightings(address: str, seen: dict[str, datetime]) -> dict[str, datetime]:
    """Store when each payment to this address was first seen; return the earliest times."""
    async with aiosqlite.connect(DATABASE_PATH) as db:
        for txid, seen_at in seen.items():
            await db.execute(
                """INSERT INTO sightings (address, txid, seen_at) VALUES (?, ?, ?)
                   ON CONFLICT (address, txid) DO UPDATE SET seen_at = MIN(seen_at, excluded.seen_at)""",
                (address, txid, seen_at.isoformat()),
            )
        await db.commit()
        rows = await db.execute_fetchall(
            "SELECT txid, seen_at FROM sightings WHERE address = ?", (address,)
        )
    return {txid: datetime.fromisoformat(seen_at) for txid, seen_at in rows}


async def save_receipt_text(invoice_id: str, text: str) -> None:
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute("UPDATE invoices SET receipt_text = ? WHERE id = ?", (text, invoice_id))
        await db.commit()


async def set_refund_address(invoice_id: str, address: str, payments_seen: int) -> bool:
    """False if a payment arrived since the caller looked."""
    async with aiosqlite.connect(DATABASE_PATH) as db:
        cursor = await db.execute(
            "UPDATE invoices SET refund_address = ? WHERE id = ? AND json_array_length(payments_json) = ?",
            (address, invoice_id, payments_seen),
        )
        await db.commit()
        return cursor.rowcount == 1


async def add_refund(refund: Refund, limit: Decimal) -> bool:
    """Save a refund unless all refunds of the invoice together would exceed the limit.
    The check and the insert share one transaction, so two clicks cannot refund money twice."""
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        rows = await db.execute_fetchall(
            "SELECT amount_zec FROM refunds WHERE invoice_id = ? AND status != 'cancelled'", (refund.invoice_id,)
        )
        if sum((Decimal(amount) for (amount,) in rows), refund.amount_zec) > limit:
            return False
        await db.execute(
            "INSERT INTO refunds (id, invoice_id, address, amount_zec, status, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (refund.id, refund.invoice_id, refund.address, str(refund.amount_zec), refund.status, refund.created_at),
        )
        await db.commit()
        return True


async def list_refunds(invoice_id: str | None = None) -> list[Refund]:
    async with aiosqlite.connect(DATABASE_PATH) as db:
        db.row_factory = aiosqlite.Row
        rows = await db.execute_fetchall(
            "SELECT * FROM refunds WHERE ? IS NULL OR invoice_id = ? ORDER BY created_at", (invoice_id, invoice_id)
        )
        return [Refund(**{**dict(row), "txids": row["txids"].split()}) for row in rows]


async def update_refund(refund: Refund) -> None:
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute(
            "UPDATE refunds SET amount_zec = ?, status = ?, txids = ? WHERE id = ?",
            (str(refund.amount_zec), refund.status, " ".join(refund.txids), refund.id),
        )
        await db.commit()


async def cancel_refund(invoice_id: str, refund_id: str) -> bool:
    async with aiosqlite.connect(DATABASE_PATH) as db:
        cursor = await db.execute(
            "UPDATE refunds SET status = 'cancelled' WHERE id = ? AND invoice_id = ? AND status = 'prepared'",
            (refund_id, invoice_id),
        )
        await db.commit()
        return cursor.rowcount == 1


async def record_ai_spend(cents: float) -> None:
    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute(
            "INSERT INTO ai_spend (at, cents) VALUES (?, ?)",
            (datetime.now(timezone.utc).isoformat(), float(cents or 0)),
        )
        await db.commit()


async def ai_account(trial: int) -> AiAccount:
    async with aiosqlite.connect(DATABASE_PATH) as db:
        packs = await db.execute_fetchall(
            "SELECT pack_invoices, payment_zec FROM invoices WHERE kind = 'ai_pack' AND status = ?",
            (InvoiceStatus.PAID.value,),
        )
        [(used,)] = await db.execute_fetchall("SELECT COUNT(*) FROM invoices WHERE ai_used = 1")
        [(spent, orders)] = await db.execute_fetchall(
            "SELECT COALESCE(SUM(cents), 0), COUNT(*) FROM ai_spend"
        )
    return AiAccount(
        trial=trial,
        bought=sum(count for count, _ in packs),
        used=used,
        earned_zec=sum((Decimal(zec) for _, zec in packs), Decimal("0")),
        spent_cents=spent,
        ai_orders=orders,
    )


def default_expiry(created_at: str) -> str:
    return (datetime.fromisoformat(created_at) + timedelta(minutes=INVOICE_TTL_MINUTES)).isoformat()


def _row_to_invoice(row) -> InvoiceData:
    items_raw = json.loads(row["items_json"])
    items = [
        LineItem(
            description=i["description"],
            quantity=i["quantity"],
            unit_price_kzt=Decimal(i["unit_price_kzt"]),
        )
        for i in items_raw
    ]
    return InvoiceData(
        id=row["id"],
        merchant_name=row["merchant_name"],
        customer_name=row["customer_name"],
        items=items,
        total_kzt=Decimal(row["total_kzt"]),
        total_zec=Decimal(row["total_zec"]),
        zec_kzt_rate=Decimal(row["zec_kzt_rate"]),
        payment_zec=Decimal(row["payment_zec"]),
        payment_uri=row["payment_uri"],
        qr_code=row["qr_code"],
        memo=row["memo"],
        address=row["address"],
        txid=row["txid"],
        status=InvoiceStatus(row["status"]),
        created_at=row["created_at"],
        # Invoices made before expiry existed get the usual time from their creation.
        expires_at=row["expires_at"] or default_expiry(row["created_at"]),
        paid_at=row["paid_at"],
        received_zec=Decimal(row["received_zec"]),
        late_zec=Decimal(row["late_zec"]),
        payments=json.loads(row["payments_json"]),
        refund_address=row["refund_address"],
        ai_cost_cents=row["ai_cost_cents"] or 0,
        kind=row["kind"],
        ai_used=bool(row["ai_used"]),
        pack_invoices=row["pack_invoices"],
        receipt_text=row["receipt_text"],
    )
