"""Durable state of the third key: recipients, decisions, freeze switch, audit log."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from thirdkey.rules import check_rules, validate
from thirdkey.policy import DAY, WEEK, Fee, Limits, Proposal, Usage, violations, zec

PEOPLE = ("director", "accountant")
MAX_OPEN_REQUESTS = 20
MIN_PASSWORD = 10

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
CREATE TABLE IF NOT EXISTS policy_explanations(
    request_id INTEGER PRIMARY KEY REFERENCES policy_requests(id), reasons TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS fees(
    proposal_id TEXT PRIMARY KEY, amount_zat INTEGER NOT NULL, paid_until REAL NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS reports(
    id INTEGER PRIMARY KEY, at REAL NOT NULL, asked_by TEXT NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS letters(
    id INTEGER PRIMARY KEY, at REAL NOT NULL, checked_by TEXT NOT NULL, level TEXT NOT NULL,
    signs TEXT NOT NULL, strangers TEXT NOT NULL, ai INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS passwords(
    person TEXT PRIMARY KEY, salt BLOB NOT NULL, hash BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS audit(
    seq INTEGER PRIMARY KEY, at REAL NOT NULL, event TEXT NOT NULL,
    data TEXT NOT NULL, prev TEXT NOT NULL, hash TEXT NOT NULL);
"""


class NotAllowed(Exception):
    pass


def _digest(prev: str, at: float, event: str, data: str) -> str:
    return hashlib.sha256(json.dumps([prev, at, event, data]).encode()).hexdigest()


def _scrypt(password: str, salt: bytes) -> bytes:
    """Slow on purpose, so a stolen database does not give the passwords away."""
    return hashlib.scrypt(unicodedata.normalize("NFKC", password).encode(), salt=salt, n=2**14, r=8, p=1)


def _plain(label: str) -> str:
    """The same name written in another case or with look-alike forms is the same name."""
    return unicodedata.normalize("NFKC", label).casefold()


class Store:
    def __init__(self, path: str | Path, limits: Limits, cooldown: float = DAY, fee: Fee | None = None):
        self.path = str(path)
        self.limits = limits
        self.cooldown = cooldown
        self.fee = fee
        with self._db() as db:
            db.executescript(SCHEMA)
            row = db.execute("SELECT value FROM settings WHERE key='clock'").fetchone()
        self._shift = float(row["value"]) if row else 0.0

    def now(self) -> float:
        return time.time() + self._shift

    def move_clock(self, seconds: float) -> None:
        """Demo only: let waiting periods and daily limits pass without waiting."""
        with self._write() as db:
            shift = self._shift + seconds
            db.execute("INSERT OR REPLACE INTO settings VALUES('clock',?)", (str(shift),))
            self._log(db, "clock_moved", {"hours": round(seconds / 3600)}, time.time() + shift)
        self._shift = shift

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

    def policy_reasons(self, rid):
        with self._db() as db:
            row = db.execute("SELECT reasons FROM policy_explanations WHERE request_id=?", (rid,)).fetchone()
            return json.loads(row[0]) if row else {}

    def propose_policy(self, who, version, rules, *, reasons=None):
        if who != "director":
            raise NotAllowed("Only the director can propose a policy.")
        raw = json.dumps(validate(rules), sort_keys=True, allow_nan=False)
        with self._write() as db:
            current, previous = self._policy(db)
            if current != version or previous == rules:
                raise NotAllowed("Policy is stale or unchanged. Refresh and review again.")
            if db.execute("SELECT 1 FROM policy_requests WHERE state='pending'").fetchone():
                raise NotAllowed("Resolve the pending policy first.")
            now = self.now()
            rid = db.execute("INSERT INTO policy_requests(base,rules,state,asked_at) VALUES(?,?,'pending',?)",
                             (version, raw, now)).lastrowid
            if reasons:
                db.execute("INSERT INTO policy_explanations VALUES(?,?)", (rid, json.dumps(reasons)))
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
            now = self.now()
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

    def is_due_fee(self, proposal: Proposal) -> bool:
        """Exactly the fee, to the address from the settings, while it is due. There is nothing for AI to judge."""
        if not self.fee or [(p.address, p.amount_zat) for p in proposal.payments] != [(self.fee.address, self.fee.zat)]:
            return False
        with self._db() as db:
            return self._paid_until(db) <= self.now()

    def credit_fees(self, sent: list[Proposal], now: float | None = None) -> None:
        """Extend the paid period once for every fee payment that is on the chain."""
        if not self.fee:
            return
        now = self.now() if now is None else now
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
            return self._violations(db, proposal, self.now() if now is None else now)

    def decide(
        self,
        proposal: Proposal,
        concerns: list[str] | None = None,
        ai: dict | None = None,
        now: float | None = None,
    ) -> str:
        """Record the decision once. `concerns` can only turn a yes into a no."""
        now = self.now() if now is None else now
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

    def may_sign(self, proposal: Proposal) -> bool:
        # A reserved retry may cross a policy change, pause or night boundary.
        # Keep the reservation counted for everyone else while checking it once here.
        with self._db() as db:
            db.execute("BEGIN")
            row = db.execute("SELECT verdict FROM decisions WHERE proposal_id=?", (proposal.id,)).fetchone()
            return bool(row and row["verdict"] == "reserved"
                        and not self._violations(db, proposal, self.now(), exclude=proposal.id))

    def reviews_today(self) -> int:
        """Paid AI checks in the last 24 hours, whatever they answered."""
        with self._db() as db:
            return db.execute(
                "SELECT COUNT(*) n FROM decisions WHERE ai NOT IN ('{}', '{\"off\": true}') AND at > ?",
                (self.now() - DAY,)).fetchone()["n"]

    def reports_today(self) -> int:
        with self._db() as db:
            return db.execute("SELECT COUNT(*) n FROM reports WHERE at > ?", (self.now() - DAY,)).fetchone()["n"]

    def save_report(self, asked_by: str, body: dict) -> None:
        with self._write() as db:
            db.execute("INSERT INTO reports(at, asked_by, body) VALUES(?,?,?)",
                       (self.now(), asked_by, json.dumps(body, ensure_ascii=False)))
            if "error" not in body:
                self._log(db, "local_report" if body.get("local_rules") else "analysed", {"by": asked_by, "findings": len(body["findings"])}, self.now())

    def last_report(self) -> dict | None:
        with self._db() as db:
            r = db.execute("SELECT * FROM reports ORDER BY id DESC LIMIT 1").fetchone()
            return {**json.loads(r["body"]), "at": r["at"], "asked_by": r["asked_by"]} if r else None

    def save_letter(self, who: str, level: str, strangers: list[str]) -> int:
        """The text of a letter is never stored, only what was found."""
        self._person(who)
        with self._write() as db:
            letter_id = db.execute(
                "INSERT INTO letters(at, checked_by, level, signs, strangers) VALUES(?,?,?,'[]',?)",
                (self.now(), who, level, json.dumps(strangers))).lastrowid
            self._log(db, "letter_checked", {"by": who, "level": level}, self.now())
            return letter_id

    def letter_sent_to_ai(self, letter_id: int) -> None:
        with self._write() as db:
            db.execute("UPDATE letters SET ai=1 WHERE id=?", (letter_id,))

    def letter_read(self, letter_id: int, level: str, signs: list[str], *, local=False) -> None:
        with self._write() as db:
            db.execute("UPDATE letters SET level=?, signs=? WHERE id=?", (level, json.dumps(signs), letter_id))
            self._log(db, "local_letter" if local else "letter_read", {"level": level, "signs": signs}, self.now())

    def letters_today(self) -> int:
        with self._db() as db:
            return db.execute("SELECT COUNT(*) n FROM letters WHERE ai=1 AND at > ?",
                              (self.now() - DAY,)).fetchone()["n"]

    def letter_warnings(self) -> dict[str, dict]:
        """The latest "stop" letter of the last 30 days for each address nobody had approved."""
        with self._db() as db:
            rows = db.execute("SELECT * FROM letters WHERE level='stop' AND at > ? ORDER BY id",
                              (self.now() - 30 * DAY,)).fetchall()
        return {a: {"at": r["at"], "by": r["checked_by"], "signs": json.loads(r["signs"])}
                for r in rows for a in json.loads(r["strangers"])}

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
                self._log(db, "signed", {"proposal": proposal_id}, self.now())

    @staticmethod
    def _person(who: str) -> None:
        if who not in PEOPLE:
            raise NotAllowed(f"{who} is not a key holder")

    def has_password(self, who: str) -> bool:
        with self._db() as db:
            return bool(db.execute("SELECT 1 FROM passwords WHERE person=?", (who,)).fetchone())

    def create_password(self, who: str, password: str) -> None:
        """Once for each person. The other person sees it in the log, so nobody can quietly take the place."""
        self._person(who)
        if len(password) < MIN_PASSWORD:
            raise NotAllowed(f"The password needs at least {MIN_PASSWORD} characters")
        salt = secrets.token_bytes(16)
        hashed = _scrypt(password, salt)
        with self._write() as db:
            if db.execute("SELECT 1 FROM passwords WHERE person=?", (who,)).fetchone():
                raise NotAllowed(f"The {who} already has a password. Sign in with it")
            db.execute("INSERT INTO passwords VALUES(?,?,?)", (who, salt, hashed))
            self._log(db, "password_created", {"by": who}, self.now())

    def sign_in(self, who: str, password: str) -> bool:
        with self._db() as db:
            row = db.execute("SELECT * FROM passwords WHERE person=?", (who,)).fetchone()
        if not row or not hmac.compare_digest(_scrypt(password, row["salt"]), row["hash"]):
            return False
        with self._write() as db:
            self._log(db, "signed_in", {"by": who}, self.now())
        return True

    def freeze(self, who: str) -> None:
        self._person(who)
        with self._write() as db:
            db.execute("INSERT OR REPLACE INTO settings VALUES('frozen','1')")
            db.execute("DELETE FROM requests WHERE kind='unfreeze' AND confirmed_by IS NULL")
            self._log(db, "frozen", {"by": who}, self.now())

    def ask(self, kind: str, who: str, address: str = "", label: str = "") -> int:
        self._person(who)
        if kind == "recipient":
            if not (address and label):
                raise NotAllowed("A recipient needs an address and a name")
            if not (address.isascii() and address.isalnum() and len(address) <= 600):
                raise NotAllowed("This is not a Zcash address")
            # Invisible characters could make the second person see something else.
            if not label.isprintable():
                raise NotAllowed("The name has hidden characters")
        now = self.now()
        with self._write() as db:
            waiting = db.execute("SELECT * FROM requests WHERE confirmed_by IS NULL").fetchall()
            if len(waiting) >= MAX_OPEN_REQUESTS:
                raise NotAllowed("Too many open requests, answer them first")
            if any(r["kind"] == kind and r["address"] == address for r in waiting):
                raise NotAllowed("This is already waiting for the second person")
            if kind == "unfreeze" and not self._frozen(db):
                raise NotAllowed("The key is already on")
            if kind == "recipient":
                known = db.execute("SELECT * FROM recipients").fetchall()
                if any(r["address"] == address for r in known):
                    raise NotAllowed("This recipient is already approved")
                if any(_plain(r["label"]) == _plain(label) for r in [*known, *waiting]):
                    raise NotAllowed("This name is already used for another address")
            rid = db.execute(
                "INSERT INTO requests(kind,address,label,asked_by,at) VALUES(?,?,?,?,?)",
                (kind, address, label, who, now),
            ).lastrowid
            self._log(db, f"{kind}_asked", {"id": rid, "by": who, "label": label}, now)
            return rid

    def confirm(self, request_id: int, who: str, now: float | None = None) -> None:
        """The second person confirms; the one who asked cannot."""
        self._person(who)
        now = self.now() if now is None else now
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

    def decline(self, request_id: int, who: str) -> None:
        """Either person can drop a request, because that only keeps the key stricter."""
        self._person(who)
        with self._write() as db:
            r = db.execute(
                "SELECT * FROM requests WHERE id=? AND confirmed_by IS NULL", (request_id,)).fetchone()
            if not r:
                raise NotAllowed("No such open request")
            db.execute("DELETE FROM requests WHERE id=?", (request_id,))
            self._log(db, f"{r['kind']}_declined", {"id": request_id, "by": who, "label": r["label"]}, self.now())

    def remove(self, address: str, who: str) -> None:
        """One person is enough to stop paying a recipient. Bringing it back takes two and the wait."""
        self._person(who)
        with self._write() as db:
            r = db.execute("SELECT label FROM recipients WHERE address=?", (address,)).fetchone()
            if not r:
                raise NotAllowed("No such recipient")
            db.execute("DELETE FROM recipients WHERE address=?", (address,))
            self._log(db, "recipient_removed", {"by": who, "label": r["label"]}, self.now())

    def snapshot(self, now: float | None = None) -> dict:
        now = self.now() if now is None else now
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

    def audit(self, limit: int = 200) -> list[dict]:
        with self._db() as db:
            rows = db.execute("SELECT * FROM audit ORDER BY seq DESC LIMIT ?", (limit,)).fetchall()
        return [{**dict(r), "data": json.loads(r["data"])} for r in rows]

    def audit_intact(self) -> bool:
        prev = ""
        with self._db() as db:
            for r in db.execute("SELECT * FROM audit ORDER BY seq"):
                if r["prev"] != prev or r["hash"] != _digest(prev, r["at"], r["event"], r["data"]):
                    return False
                prev = r["hash"]
        return True
