"""Durable state of the third key: recipients, decisions, freeze switch, audit log."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from thirdkey.rules import check_rules, validate
from thirdkey.policy import DAY, WEEK, Fee, Limits, Proposal, Usage, violations, zec

PEOPLE = ("director", "accountant")

SCHEMA = """
CREATE TABLE IF NOT EXISTS recipients(
    address TEXT PRIMARY KEY, label TEXT NOT NULL, active_from REAL NOT NULL);
CREATE TABLE IF NOT EXISTS decisions(
    proposal_id TEXT PRIMARY KEY, author TEXT NOT NULL, total_zat INTEGER NOT NULL,
    verdict TEXT NOT NULL CHECK(verdict IN ('reserved','signed','refused')),
    reasons TEXT NOT NULL, ai TEXT NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS payments(
    proposal_id TEXT NOT NULL REFERENCES decisions(proposal_id),
    address TEXT NOT NULL, amount_zat INTEGER NOT NULL, memo TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS requests(
    id INTEGER PRIMARY KEY, kind TEXT NOT NULL CHECK(kind IN ('recipient','unfreeze')),
    address TEXT NOT NULL DEFAULT '', label TEXT NOT NULL DEFAULT '',
    asked_by TEXT NOT NULL, confirmed_by TEXT, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS policy_requests(
    id INTEGER PRIMARY KEY, base INTEGER NOT NULL, rules TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('pending','approved','rejected')),
    asked_at REAL NOT NULL, resolved_at REAL);
CREATE TABLE IF NOT EXISTS fees(
    proposal_id TEXT PRIMARY KEY, amount_zat INTEGER NOT NULL, paid_until REAL NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit(
    seq INTEGER PRIMARY KEY, at REAL NOT NULL, event TEXT NOT NULL,
    data TEXT NOT NULL, prev TEXT NOT NULL, hash TEXT NOT NULL);
"""


class NotAllowed(Exception):
    pass


def _digest(prev: str, at: float, event: str, data: str) -> str:
    return hashlib.sha256(json.dumps([prev, at, event, data]).encode()).hexdigest()


class Store:
    def __init__(self, path: str | Path, limits: Limits, cooldown: float = DAY, fee: Fee | None = None):
        self.path = str(path)
        self.limits = limits
        self.cooldown = cooldown
        self.fee = fee
        with self._db() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA synchronous=FULL")
        try:
            yield db
        finally:
            db.close()

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        """One writer at a time, so two proposals can never share the same headroom."""
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")

    @staticmethod
    def _log(db: sqlite3.Connection, event: str, data: dict, at: float) -> None:
        last = db.execute("SELECT hash FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
        prev = last["hash"] if last else ""
        text = json.dumps(data, sort_keys=True)
        db.execute(
            "INSERT INTO audit(at,event,data,prev,hash) VALUES(?,?,?,?,?)",
            (at, event, text, prev, _digest(prev, at, event, text)),
        )

    @staticmethod
    def _frozen(db: sqlite3.Connection) -> bool:
        row = db.execute("SELECT value FROM settings WHERE key='frozen'").fetchone()
        return bool(row and row["value"] == "1")

    @staticmethod
    def _usage(db: sqlite3.Connection, now: float, exclude: str | None = None) -> Usage:
        # Reserved counts as spent: a signature may already be out.
        spent = "verdict IN ('reserved','signed') AND at > ? AND proposal_id IS NOT ?"
        day = db.execute(
            f"SELECT COALESCE(SUM(total_zat),0) z, COUNT(*) n FROM decisions WHERE {spent}",
            (now - DAY, exclude),
        ).fetchone()
        week = db.execute(
            f"SELECT COALESCE(SUM(total_zat),0) z FROM decisions WHERE {spent}", (now - WEEK, exclude)
        ).fetchone()
        payees = db.execute(
            "SELECT p.address a, SUM(p.amount_zat) z FROM payments p "
            f"JOIN decisions d USING(proposal_id) WHERE {spent} GROUP BY p.address",
            (now - DAY, exclude),
        ).fetchall()
        return Usage(day["z"], week["z"], day["n"], {r["a"]: r["z"] for r in payees})

    @staticmethod
    def _policy(db):
        row = db.execute("SELECT id,rules FROM policy_requests WHERE state='approved' ORDER BY id DESC LIMIT 1").fetchone()
        return (row["id"], validate(json.loads(row["rules"]))) if row else (0, {})

    def policies(self):
        with self._db() as db:
            db.execute("BEGIN")
            version, rules = self._policy(db)
            pending = db.execute("SELECT id,rules FROM policy_requests WHERE state='pending'").fetchone()
            return version, rules, ({"id": pending["id"], "rules": validate(json.loads(pending["rules"]))}
                                    if pending else None)

    def propose_policy(self, who, version, rules):
        if who != "director":
            raise NotAllowed("Only the director can propose a policy.")
        raw = json.dumps(validate(rules), sort_keys=True, allow_nan=False)
        with self._write() as db:
            current, previous = self._policy(db)
            if current != version or previous == rules:
                raise NotAllowed("Policy is stale or unchanged. Refresh and review again.")
            if db.execute("SELECT 1 FROM policy_requests WHERE state='pending'").fetchone():
                raise NotAllowed("Resolve the pending policy first.")
            now = time.time()
            rid = db.execute("INSERT INTO policy_requests(base,rules,state,asked_at) VALUES(?,?,'pending',?)",
                             (version, raw, now)).lastrowid
            self._log(db, "policy_proposed", {"id": rid, "by": who, "base": version, "rules": rules}, now)
            return rid

    def resolve_policy(self, who, rid, approve):
        self._person(who)
        if approve and who != "accountant":
            raise NotAllowed("Only the accountant can confirm the director's proposal.")
        with self._write() as db:
            row = db.execute("SELECT * FROM policy_requests WHERE id=? AND state='pending'", (rid,)).fetchone()
            if not row or row["base"] != self._policy(db)[0]:
                raise NotAllowed("This request is no longer pending. Check the active rules below. "
                                 "To remove an active rule, the director must request a new approval.")
            rules = validate(json.loads(row["rules"]))
            now = time.time()
            state = "approved" if approve else "rejected"
            db.execute("UPDATE policy_requests SET state=?, resolved_at=? WHERE id=?", (state, now, rid))
            if approve:
                db.execute("DELETE FROM settings WHERE key='refusals'")
            self._log(db, "policy_" + state, {"id": rid, "by": who, "rules": rules}, now)

    @staticmethod
    def _pause(db):
        row = db.execute("SELECT value FROM settings WHERE key='pause_until'").fetchone()
        return float(row[0]) if row else 0

    def _record_outcome(self, db, verdict, now, rules):
        # A refusal during a pause must never extend it. Successful reservations reset the streak.
        if "cooloff_hours" not in rules or self._pause(db) > now:
            return
        row = db.execute("SELECT value FROM settings WHERE key='refusals'").fetchone()
        streak = (int(row[0]) if row else 0) + 1 if verdict == "refused" else 0
        if streak >= rules["cooloff_after_refusals"]:
            until = now + rules["cooloff_hours"] * 3600
            db.execute("INSERT OR REPLACE INTO settings VALUES('pause_until',?)", (str(until),))
            self._log(db, "policy_pause", {"until": until}, now)
            streak = 0
        db.execute("INSERT OR REPLACE INTO settings VALUES('refusals',?)", (str(streak),))

    def _violations(self, db: sqlite3.Connection, proposal: Proposal, now: float, exclude=None) -> list[str]:
        active = {r["address"]: r["active_from"] for r in db.execute("SELECT * FROM recipients")}
        usage = self._usage(db, now, exclude)
        found = violations(proposal, self.limits, usage, active, self._frozen(db), now)
        _, rules = self._policy(db)
        counts = {}
        if "max_payments_per_payee_24h" in rules:
            counts = dict(db.execute(
                "SELECT p.address, COUNT(DISTINCT d.proposal_id) FROM payments p JOIN decisions d USING(proposal_id) "
                "WHERE d.verdict IN ('reserved','signed') AND d.at > ? AND d.proposal_id IS NOT ? "
                "GROUP BY p.address", (now - DAY, exclude)))
        found.extend(check_rules(rules, proposal, self.limits, usage, active, counts, self._pause(db), now))
        # The fee itself can always be paid, but it passes the same rules as any payment.
        if self.fee and self._paid_until(db) <= now and any(
                p.address != self.fee.address for p in proposal.payments):
            found.append(f"The key's fee is due: {zec(self.fee.zat)} for {self.fee.days} days")
        return found

    @staticmethod
    def _paid_until(db: sqlite3.Connection) -> float:
        return db.execute("SELECT COALESCE(MAX(paid_until),0) t FROM fees").fetchone()["t"]

    def credit_fees(self, sent: list[Proposal], now: float | None = None) -> None:
        """Extend the paid period once for every fee payment that is on the chain."""
        if not self.fee:
            return
        now = time.time() if now is None else now
        for proposal in sent:
            amount = sum(p.amount_zat for p in proposal.payments if p.address == self.fee.address)
            periods = amount // self.fee.zat
            if not periods:
                continue
            with self._write() as db:
                if db.execute("SELECT 1 FROM fees WHERE proposal_id=?", (proposal.id,)).fetchone():
                    continue
                until = max(now, self._paid_until(db)) + periods * self.fee.days * DAY
                db.execute("INSERT INTO fees VALUES(?,?,?,?)", (proposal.id, amount, until, now))
                self._log(db, "fee_paid", {"proposal": proposal.id, "zat": amount, "until": until}, now)

    def check(self, proposal: Proposal, now: float | None = None) -> list[str]:
        with self._db() as db:
            return self._violations(db, proposal, time.time() if now is None else now)

    def may_sign(self, proposal: Proposal) -> bool:
        # A reserved retry may cross a policy change, pause or night boundary.
        # Keep the reservation counted for everyone else while checking it once here.
        with self._db() as db:
            db.execute("BEGIN")
            row = db.execute("SELECT verdict FROM decisions WHERE proposal_id=?", (proposal.id,)).fetchone()
            return bool(row and row["verdict"] == "reserved"
                        and not self._violations(db, proposal, time.time(), exclude=proposal.id))

    def decide(
        self,
        proposal: Proposal,
        concerns: list[str] | None = None,
        ai: dict | None = None,
        now: float | None = None,
    ) -> str:
        """Record the decision once. `concerns` can only turn a yes into a no."""
        now = time.time() if now is None else now
        with self._write() as db:
            known = db.execute(
                "SELECT verdict FROM decisions WHERE proposal_id=?", (proposal.id,)
            ).fetchone()
            if known:
                return known["verdict"]
            reasons = self._violations(db, proposal, now) + list(concerns or [])
            verdict = "refused" if reasons else "reserved"
            db.execute(
                "INSERT INTO decisions VALUES(?,?,?,?,?,?,?)",
                (proposal.id, proposal.author, proposal.total_zat, verdict,
                 json.dumps(reasons), json.dumps(ai or {}), now),
            )
            db.executemany(
                "INSERT INTO payments VALUES(?,?,?,?)",
                [(proposal.id, p.address, p.amount_zat, p.memo) for p in proposal.payments],
            )
            version, rules = self._policy(db)
            self._record_outcome(db, verdict, now, rules)
            self._log(db, verdict, {"proposal": proposal.id, "policy": version, "zat": proposal.total_zat,
                                    "reasons": reasons}, now)
            return verdict

    def verdict(self, proposal_id: str) -> str | None:
        with self._db() as db:
            row = db.execute(
                "SELECT verdict FROM decisions WHERE proposal_id=?", (proposal_id,)
            ).fetchone()
            return row["verdict"] if row else None

    def frozen(self) -> bool:
        with self._db() as db:
            return self._frozen(db)

    def mark_signed(self, proposal_id: str) -> None:
        with self._write() as db:
            changed = db.execute(
                "UPDATE decisions SET verdict='signed' WHERE proposal_id=? AND verdict='reserved'",
                (proposal_id,),
            ).rowcount
            if changed:
                self._log(db, "signed", {"proposal": proposal_id}, time.time())

    @staticmethod
    def _person(who: str) -> None:
        if who not in PEOPLE:
            raise NotAllowed(f"{who} is not a key holder")

    def freeze(self, who: str) -> None:
        self._person(who)
        with self._write() as db:
            db.execute("INSERT OR REPLACE INTO settings VALUES('frozen','1')")
            db.execute("DELETE FROM requests WHERE kind='unfreeze' AND confirmed_by IS NULL")
            self._log(db, "frozen", {"by": who}, time.time())

    def ask(self, kind: str, who: str, address: str = "", label: str = "") -> int:
        self._person(who)
        if kind == "recipient" and not (address and label):
            raise NotAllowed("A recipient needs an address and a name")
        now = time.time()
        with self._write() as db:
            if address and db.execute(
                "SELECT 1 FROM recipients WHERE address=?", (address,)
            ).fetchone():
                raise NotAllowed("This recipient is already approved")
            rid = db.execute(
                "INSERT INTO requests(kind,address,label,asked_by,at) VALUES(?,?,?,?,?)",
                (kind, address, label, who, now),
            ).lastrowid
            self._log(db, f"{kind}_asked", {"id": rid, "by": who, "label": label}, now)
            return rid

    def confirm(self, request_id: int, who: str, now: float | None = None) -> None:
        """The second person confirms; the one who asked cannot."""
        self._person(who)
        now = time.time() if now is None else now
        with self._write() as db:
            r = db.execute(
                "SELECT * FROM requests WHERE id=? AND confirmed_by IS NULL", (request_id,)
            ).fetchone()
            if not r:
                raise NotAllowed("No such open request")
            if r["asked_by"] == who:
                raise NotAllowed("A different person must confirm")
            db.execute("UPDATE requests SET confirmed_by=? WHERE id=?", (who, request_id))
            if r["kind"] == "recipient":
                db.execute(
                    "INSERT INTO recipients VALUES(?,?,?) ON CONFLICT(address) DO NOTHING",
                    (r["address"], r["label"], now + self.cooldown),
                )
            else:
                db.execute("INSERT OR REPLACE INTO settings VALUES('frozen','0')")
            self._log(db, f"{r['kind']}_confirmed", {"id": request_id, "by": who}, now)

    def snapshot(self, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        with self._db() as db:
            rows = lambda q, *a: [dict(r) for r in db.execute(q, a)]
            decisions = rows("SELECT * FROM decisions ORDER BY at DESC LIMIT 100")
            for d in decisions:
                d["reasons"], d["ai"] = json.loads(d["reasons"]), json.loads(d["ai"])
                d["payments"] = rows(
                    "SELECT p.*, r.label FROM payments p LEFT JOIN recipients r USING(address) "
                    "WHERE proposal_id=?", d["proposal_id"])
            return {
                "frozen": self._frozen(db),
                "pause_until": self._pause(db),
                "pending_policy": bool(db.execute("SELECT 1 FROM policy_requests WHERE state='pending'").fetchone()),
                "usage": self._usage(db, now),
                "recipients": rows("SELECT * FROM recipients ORDER BY label"),
                "requests": rows("SELECT * FROM requests WHERE confirmed_by IS NULL ORDER BY id"),
                "decisions": decisions,
                "paid_until": self._paid_until(db),
            }

    def audit_intact(self) -> bool:
        prev = ""
        with self._db() as db:
            for r in db.execute("SELECT * FROM audit ORDER BY seq"):
                if r["prev"] != prev or r["hash"] != _digest(prev, r["at"], r["event"], r["data"]):
                    return False
                prev = r["hash"]
        return True
