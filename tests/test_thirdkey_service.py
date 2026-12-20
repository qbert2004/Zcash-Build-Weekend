import asyncio
import json
import sys
import time

import pytest

from thirdkey.policy import DAY, Fee, Limits, Payment, Proposal
from thirdkey.service import Service
from thirdkey.signer import SignerError, ZafeSigner
from thirdkey.store import Store

LIMITS = Limits(100, 150, 400, 150, 10)
A, B, C = "a" * 32, "b" * 32, "c" * 32


class FakeSigner:
    def __init__(self, *proposals):
        self.waiting, self.sent, self.signed, self.refused, self.broken = list(proposals), [], [], [], set()
        self.refills = 0

    def refill(self):
        self.refills += 1
        if "refill" in self.broken:
            raise SignerError("no relay")

    def proposals(self):
        return self.waiting, self.sent

    def sign(self, pid):
        if pid in self.broken:
            raise SignerError("crash")
        self.signed.append(pid)

    def refuse(self, pid):
        self.refused.append(pid)


class FakeAI:
    def __init__(self, suspicious=False):
        self.suspicious, self.calls = suspicious, 0

    async def __call__(self, prompt):
        self.calls += 1
        return {"description": json.dumps({"suspicious": self.suspicious, "reason": "r"})}


def pay(pid, zat=60, to="good"):
    return Proposal(pid, "x", (Payment(to, zat),))


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "k.sqlite", LIMITS, cooldown=0)
    s.confirm(s.ask("recipient", "director", "good", "Good"), "accountant")
    return s


def tick(store, signer, ai):
    asyncio.run(Service(store, signer, ai).tick())


def test_good_payment_is_signed_once(store):
    signer, ai = FakeSigner(pay(A)), FakeAI()
    tick(store, signer, ai)
    tick(store, signer, ai)
    assert signer.signed == [A] and ai.calls == 1 and store.verdict(A) == "signed"


def test_rule_violation_never_reaches_the_ai(store):
    signer, ai = FakeSigner(pay(A, to="evil")), FakeAI()
    tick(store, signer, ai)
    assert signer.signed == [] and signer.refused == [A] and ai.calls == 0


def test_fooled_ai_cannot_break_the_daily_limit(store):
    signer = FakeSigner(pay(A), pay(B), pay(C))
    tick(store, signer, FakeAI(suspicious=False))
    assert signer.signed == [A, B] and signer.refused == [C]


def test_suspicious_payment_goes_to_people(store):
    signer = FakeSigner(pay(A))
    tick(store, signer, FakeAI(suspicious=True))
    assert signer.signed == [] and store.verdict(A) == "refused"


def test_crash_after_reserve_keeps_the_money_counted_and_retries(store):
    signer = FakeSigner(pay(A))
    signer.broken.add(A)
    tick(store, signer, FakeAI())
    assert store.verdict(A) == "reserved" and store.snapshot()["usage"].day_zat == 60
    signer.broken.clear()
    tick(store, signer, FakeAI())
    assert store.verdict(A) == "signed" and store.snapshot()["usage"].day_zat == 60


def test_freeze_stops_a_retry(store):
    signer = FakeSigner(pay(A))
    signer.broken.add(A)
    tick(store, signer, FakeAI())
    signer.broken.clear()
    store.freeze("director")
    tick(store, signer, FakeAI())
    assert signer.signed == []


def test_removing_the_recipient_stops_a_retry(store):
    signer = FakeSigner(pay(A))
    signer.broken.add(A)
    tick(store, signer, FakeAI())
    signer.broken.clear()
    store.remove("good", "director")
    tick(store, signer, FakeAI())
    assert signer.signed == [] and "not on the approved list" in store.check(pay(B))[0]


def test_a_thief_cannot_order_paid_ai_checks_without_end(store):
    signer, ai = FakeSigner(*[pay(f"{i:032x}", zat=1) for i in range(40)]), FakeAI(suspicious=True)
    tick(store, signer, ai)
    assert ai.calls == 3 * LIMITS.payments_per_day and signer.signed == [] and len(signer.refused) == 40


def test_one_broken_proposal_does_not_block_the_next(store):
    signer = FakeSigner(pay(A), pay(B))
    signer.broken.add(A)
    tick(store, signer, FakeAI())
    assert signer.signed == [B]


def fake_zafe(tmp_path, body):
    script = tmp_path / "zafe.py"
    script.write_text("import sys, json\nsys.stdout.reconfigure(encoding='utf-8')\n" + body, encoding="utf-8")
    return ZafeSigner([sys.executable, str(script)])


def test_zafe_output_is_parsed(tmp_path):
    rows = [{"id": B, "status": "Open", "author": "x", "created_at": 2, "payments": []},
            {"id": A, "status": "Open", "author": "x", "created_at": 1,
             "payments": [{"address": "u1", "amount_zat": 5, "memo": "чай"}]},
            {"id": C, "status": "Broadcast", "author": "x", "created_at": 0, "payments": [], "mined_height": 7},
            {"id": "d" * 32, "status": "Broadcast", "author": "x", "created_at": 0, "payments": []}]
    z = fake_zafe(tmp_path, f"print(json.dumps({rows!r}))")
    got, sent = z.proposals()
    assert [p.id for p in got] == [A, B] and got[0].payments == (Payment("u1", 5, "чай"),)
    assert [p.id for p in sent] == [C], "a payment that is not in a block is not paid"
    assert z.network["d" * 32]["block"] is None and z.network[C]["block"] == 7


def test_approval_without_signature_is_an_error(tmp_path):
    with pytest.raises(SignerError):
        fake_zafe(tmp_path, "print('verified and approved: 1 payment(s)')").sign(A)
    fake_zafe(tmp_path, "print('verified and approved and signed: 1 payment(s)')").sign(A)


def test_bad_id_and_failed_command_are_errors(tmp_path):
    z = fake_zafe(tmp_path, "print('nope', file=sys.stderr); sys.exit(1)")
    with pytest.raises(SignerError):
        z.sign("--home")
    with pytest.raises(SignerError, match="nope"):
        z.refuse(A)


def test_without_ai_the_rules_still_hold_and_the_record_says_so(store):
    signer = FakeSigner(pay(A), pay(B), pay(C), pay("d" * 32, zat=1, to="evil"))
    tick(store, signer, None)
    assert signer.signed == [A, B] and signer.refused == [C, "d" * 32]
    assert all(d["ai"] == {"off": True} for d in store.snapshot()["decisions"])


@pytest.fixture
def paid_store(tmp_path):
    s = Store(tmp_path / "fee.sqlite", LIMITS, cooldown=0, fee=Fee("feeaddr", 5, 30))
    for address in ("good", "feeaddr"):
        s.confirm(s.ask("recipient", "director", address, address), "accountant")
    return s


def test_unpaid_key_signs_only_its_own_fee(paid_store):
    signer = FakeSigner(pay(A), pay(B, zat=5, to="feeaddr"))
    tick(paid_store, signer, FakeAI())
    assert signer.refused == [A] and signer.signed == [B]
    # A signature is not a payment: the fee counts only once it is on the chain.
    signer.waiting = [pay(C)]
    tick(paid_store, signer, FakeAI())
    assert C in signer.refused
    signer.waiting, signer.sent = [pay("d" * 32)], [pay(B, zat=5, to="feeaddr")]
    tick(paid_store, signer, FakeAI())
    assert signer.signed == [B, "d" * 32]


def test_fee_is_credited_once_and_runs_out(paid_store):
    fee, now = pay(B, zat=5, to="feeaddr"), float(int(time.time()) + 1)
    for _ in range(3):
        paid_store.credit_fees([fee, pay(C, zat=4, to="feeaddr"), pay(A)], now)
    assert paid_store.snapshot()["paid_until"] == now + 30 * DAY
    assert paid_store.check(pay(A), now + 29 * DAY) == []
    assert "fee is due" in paid_store.check(pay(A), now + 30 * DAY)[0]
    paid_store.credit_fees([pay("e" * 32, zat=10, to="feeaddr")], now)
    assert paid_store.snapshot()["paid_until"] == now + 90 * DAY and paid_store.audit_intact()


def test_fee_cannot_be_bundled_with_another_payment(paid_store):
    both = Proposal(A, "x", (Payment("feeaddr", 5), Payment("good", 60)))
    assert "fee is due" in paid_store.check(both)[0]


def test_stock_of_signatures_is_refilled_at_start_and_after_each_new_payment(store):
    signer = FakeSigner()
    service = Service(store, signer, FakeAI())
    passes = lambda n=1: [asyncio.run(service.tick()) for _ in range(n)]
    passes(3)
    assert signer.refills == 1, "once at the start"
    signer.waiting = [pay(A), pay(B, to="evil")]
    passes(3)
    assert signer.refills == 2 and signer.signed and signer.refused == [B]
    signer.broken.add("refill")
    signer.waiting.append(pay(C, zat=1))
    passes(2)
    assert signer.refills == 4 and C in signer.signed, "a failed refill is repeated and stops nothing"


def test_ai_cannot_lock_the_key_by_refusing_its_fee(paid_store):
    signer, ai = FakeSigner(pay(A, zat=5, to="feeaddr")), FakeAI(suspicious=True)
    tick(paid_store, signer, ai)
    assert signer.signed == [A] and ai.calls == 0, "the address and the amount come from the settings"
    assert paid_store.snapshot()["decisions"][0]["ai"] == {"off": True}, "the panel says that AI did not look"
    signer.waiting = [pay(B, zat=4, to="feeaddr")]
    tick(paid_store, signer, ai)
    assert signer.refused == [B] and ai.calls == 1, "another amount is an ordinary payment"
    paid_store.credit_fees([pay(A, zat=5, to="feeaddr")])
    signer.waiting = [pay(C, zat=5, to="feeaddr")]
    tick(paid_store, signer, ai)
    assert signer.refused == [B, C] and ai.calls == 2, "a second fee while the key is paid is checked"


def test_due_fee_still_obeys_the_rules(paid_store):
    paid_store.freeze("director")
    signer = FakeSigner(pay(A, zat=5, to="feeaddr"))
    tick(paid_store, signer, FakeAI())
    assert signer.refused == [A] and not signer.signed
