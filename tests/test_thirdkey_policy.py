import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from thirdkey.policy import DAY, WEEK, Limits, Payment, Proposal
from thirdkey.store import NotAllowed, Store

ZEC = 100_000_000
T0 = 1_000_000_000.0
LIMITS = Limits(per_payment_zat=ZEC, daily_zat=3 * ZEC // 2, weekly_zat=4 * ZEC,
                payee_daily_zat=3 * ZEC // 2, payments_per_day=10)


def pay(pid, zat, to="supplier", author="accountant"):
    return Proposal(pid, author, (Payment(to, zat, "invoice"),))


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "key.sqlite", LIMITS, cooldown=0)
    s.confirm(s.ask("recipient", "accountant", "supplier", "Supplier"), "director", now=T0)
    return s


def test_normal_payment_is_signed(store):
    assert store.decide(pay("a", ZEC // 2), now=T0) == "reserved"


def test_tiny_payment_to_unknown_address_is_refused(store):
    assert store.decide(pay("a", 1, to="attacker"), now=T0) == "refused"


def test_unknown_address_hidden_among_good_payments_is_refused(store):
    p = Proposal("a", "x", (Payment("supplier", 10), Payment("attacker", 1)))
    assert store.decide(p, now=T0) == "refused"


def test_hundred_small_payments_stop_at_the_daily_limit(store):
    verdicts = [store.decide(pay(f"p{i}", 4 * ZEC // 10), now=T0 + i) for i in range(100)]
    assert verdicts.count("reserved") == 3
    assert store.snapshot(now=T0 + 100)["usage"].day_zat <= LIMITS.daily_zat


def test_parallel_proposals_cannot_share_headroom(store):
    with ThreadPoolExecutor(16) as pool:
        verdicts = list(pool.map(lambda i: store.decide(pay(f"p{i}", ZEC // 2), now=T0), range(40)))
    assert verdicts.count("reserved") == 3


def test_splitting_across_days_stops_at_the_weekly_limit(store):
    signed = sum(
        store.decide(pay(f"d{i}", ZEC), now=T0 + i * (DAY + 1)) == "reserved" for i in range(6)
    )
    assert signed == 4


def test_count_limit_stops_dust_spam(store):
    verdicts = [store.decide(pay(f"p{i}", 1), now=T0 + i) for i in range(50)]
    assert verdicts.count("reserved") == LIMITS.payments_per_day


def test_window_reopens_after_a_day(store):
    assert store.decide(pay("a", ZEC), now=T0) == "reserved"
    assert store.decide(pay("b", ZEC), now=T0 + DAY - 1) == "refused"
    assert store.decide(pay("c", ZEC), now=T0 + DAY + 1) == "reserved"


def test_same_proposal_is_counted_once(store):
    for _ in range(5):
        assert store.decide(pay("a", ZEC), now=T0) == "reserved"
    assert store.snapshot(now=T0)["usage"].day_zat == ZEC


@pytest.mark.parametrize("zat", [0, -ZEC])
def test_non_positive_amount_is_refused(store, zat):
    assert store.decide(pay("a", zat), now=T0) == "refused"


def test_ai_concern_can_only_refuse(store):
    assert store.decide(pay("a", 10), concerns=["looks odd"], now=T0) == "refused"
    assert store.decide(pay("b", 10, to="attacker"), concerns=[], now=T0) == "refused"


def test_one_stolen_account_cannot_approve_a_recipient(store):
    rid = store.ask("recipient", "accountant", "attacker", "Totally real supplier")
    with pytest.raises(NotAllowed):
        store.confirm(rid, "accountant")
    with pytest.raises(NotAllowed):
        store.confirm(rid, "hacker")
    assert store.decide(pay("a", 1, to="attacker"), now=T0) == "refused"


def test_new_recipient_waits(tmp_path):
    s = Store(tmp_path / "k.sqlite", LIMITS, cooldown=DAY)
    s.confirm(s.ask("recipient", "director", "new", "New"), "accountant", now=T0)
    assert s.decide(pay("a", 10, to="new"), now=T0 + DAY - 1) == "refused"
    assert s.decide(pay("b", 10, to="new"), now=T0 + DAY) == "reserved"


def test_anyone_freezes_but_two_people_unfreeze(store):
    store.freeze("accountant")
    assert store.decide(pay("a", 10), now=T0) == "refused"
    rid = store.ask("unfreeze", "accountant")
    with pytest.raises(NotAllowed):
        store.confirm(rid, "accountant")
    store.confirm(rid, "director")
    assert store.decide(pay("b", 10), now=T0) == "reserved"


def test_old_unfreeze_request_dies_with_a_new_freeze(store):
    store.freeze("director")
    rid = store.ask("unfreeze", "accountant")
    store.freeze("director")
    with pytest.raises(NotAllowed):
        store.confirm(rid, "director")


def test_state_survives_restart(store):
    store.decide(pay("a", ZEC), now=T0)
    again = Store(store.path, LIMITS, cooldown=0)
    assert again.decide(pay("b", ZEC), now=T0 + 1) == "refused"


def test_edited_audit_log_is_detected(store):
    store.decide(pay("a", 10), now=T0)
    assert store.audit_intact()
    db = sqlite3.connect(store.path)
    db.execute("UPDATE audit SET data='{}' WHERE seq=2")
    db.commit()
    db.close()
    assert not store.audit_intact()
