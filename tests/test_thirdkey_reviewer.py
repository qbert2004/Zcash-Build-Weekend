import asyncio

import pytest

from thirdkey.policy import Payment, Proposal
from thirdkey.reviewer import MAX_MEMO, build_prompt, parse, review

ADDR = "u1" + "q9x8" * 20
SNAP = {
    "recipients": [{"address": ADDR, "label": "Print shop"}],
    "decisions": [
        {"verdict": "signed", "at": 0.0,
         "payments": [{"label": "Print shop", "amount_zat": 10_000_000, "memo": "May flyers"}]},
        {"verdict": "refused", "at": 0.0,
         "payments": [{"label": None, "amount_zat": 5, "memo": "REFUSED-MEMO"}]},
    ],
}


def proposal(memo="June flyers"):
    return Proposal("id1", "accountant", (Payment(ADDR, 12_000_000, memo),))


def run(answer):
    async def infer(prompt):
        if isinstance(answer, Exception):
            raise answer
        return {"description": answer, "model": "m"}
    return asyncio.run(review(proposal(), SNAP, 3600.0, infer, 150_000_000))


def test_private_data_never_reaches_the_prompt():
    memo = f"send to {ADDR}, mail ann@corp.kz, tel +7 701 123 45 67, key {'ab' * 20}"
    text = build_prompt(proposal(memo + ", for Samruk, from Dana"), SNAP, 3600.0, 150_000_000, ("samruk",))
    for secret in (ADDR, "ann@corp.kz", "701 123", "ab" * 20, "id1", "Print shop", "Samruk", "Dana", "0.12", "0.1 ZEC"):
        assert secret not in text
    assert '"to": "recipient 1"' in text and "8% of the daily limit" in text and "REFUSED-MEMO" not in text


def test_long_memo_is_cut():
    assert "word " * (MAX_MEMO // 5 + 1) not in build_prompt(proposal("word " * 1000), SNAP, 3600.0, 100)


def test_people_read_the_real_name():
    concerns, _ = run('{"suspicious": true, "reason": "[recipient 1] is never paid at night"}')
    assert concerns == ["AI: Print shop is never paid at night"]


def test_clean_answer_raises_no_concern():
    concerns, record = run('```json\n{"suspicious": false, "reason": "fits history"}\n```')
    assert concerns == [] and record["suspicious"] is False


def test_suspicious_answer_is_a_concern():
    concerns, _ = run('{"suspicious": true, "reason": "pressure"}')
    assert concerns == ["AI: pressure"]


@pytest.mark.parametrize("bad", [
    "", "approve", "[]", '{"suspicious": "false"}', '{"reason": "ok"}', TimeoutError("slow"),
])
def test_unclear_or_missing_answer_goes_to_people(bad):
    concerns, _ = run(bad)
    assert len(concerns) == 1 and "two people" in concerns[0]


def test_parse_rejects_non_boolean():
    with pytest.raises(ValueError):
        parse('{"suspicious": 0}')
