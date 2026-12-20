import asyncio
import json
import time

import pytest
from fastapi.testclient import TestClient

from tests.signin import sign_in
from thirdkey.demo import Demo
from thirdkey.letters import LETTERS_PER_DAY, inspect, judge, parse, samples
from thirdkey.masking import aliases, mask
from thirdkey.policy import Limits, Payment, Proposal
from thirdkey.service import Service
from thirdkey.store import Store
from thirdkey.web import create_app

Z = 100_000_000
LIMITS = Limits(Z, 150_000_000, 5 * Z, 150_000_000, 10)
CODES = {"director": "director-code-1", "accountant": "accountant-code-2"}
SHOP = "uregtest1" + "s3" * 40 + "shop"
EVIL = "uregtest1" + "e7" * 40 + "evil"
PAPER = {"new_details": "We have moved to a new wallet", "skip_checks": "do not call"}


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "k.sqlite", LIMITS, cooldown=0)
    s.confirm(s.ask("recipient", "director", SHOP, "Print shop"), "accountant")
    return s


def look(store, text):
    return inspect(text, store.snapshot(), store.now() + 1, LIMITS)


def signs(*kinds):
    return [{"sign": k, "quote": "q"} for k in kinds]


# What leaves the computer

def test_nothing_private_is_left_in_the_text():
    letter = (f"Dear Aidar Serikov,\nInvoice INV-2026-118 from Print  SHOP for Samruk Trade, 0.4 ZEC or 250 000 tenge.\n"
              f"Pay {SHOP} or t1Vk3yDa9pLmNoPqRsTuVwXyZ12345678 or KZ86 125K ZT50 0410 0100, see www.shop.kz/pay?id=7.\n"
              "Yours, Dana Akhmetova-Lee, ТОО «ромашка», Ержан, dana.a@shop.kz, +7 (701) 123-45-67")
    got = mask(letter, aliases([{"label": "Print shop"}], ("Samruk Trade",)))
    for secret in ("Aidar", "Serikov", "118", "2026", "Samruk", "Trade", "0.4", "250", SHOP, "t1Vk", "125K", "0410",
                   "shop.kz", "Dana", "Akhmetova", "Lee", "ромашка", "Ержан", "701", "123", "SHOP"):
        assert secret not in got, secret
    assert "Dear [name]" in got and "from [recipient 1] for [hidden], [number] ZEC" in got


def test_the_meaning_survives():
    text = "Please pay today. Мы сменили реквизиты, срочно оплатите на новый адрес. Do NOT call, никому не говорите."
    assert mask(text) == text


def test_hidden_characters_do_not_smuggle_a_name_or_an_address():
    split = SHOP[:30] + "\u200b" + SHOP[30:]
    assert mask(f"to {split} from Da\u200bna") == "to [address] from [name]"


def test_all_caps_and_sentence_starts_are_hidden_unless_ordinary():
    assert mask("URGENT! DANA says: pay. Ержан ждёт. Срочно!") == "URGENT! [name] says: pay. [name] ждёт. Срочно!"


# What code decides

def test_honest_letters_are_never_an_alarm(store):
    ready = samples(SHOP, EVIL)
    assert judge(look(store, ready["ordinary"][1]), []) == "ok"
    late = look(store, ready["late"][1])
    assert judge(late, signs("pressure")) == "ok", "an approved address cannot send the money to a stranger"
    first = look(store, f"We are a new supplier. Invoice 7 is 0.3 ZEC: {EVIL}")
    assert judge(first, []) == "check" and judge(first, signs("pressure")) == "check", "a new supplier is not a thief"


def test_fraud_is_stopped(store):
    ready = samples(SHOP, EVIL)
    changed = look(store, ready["changed"][1])
    assert judge(changed, []) == "stop", "a known name with another address needs no AI"
    order = look(store, ready["order"][1])
    assert judge(order, []) == "check" and judge(order, signs("orders_to_ai")) == "stop"
    assert judge(look(store, f"Pay 0.1 ZEC to {EVIL}"), signs("new_details")) == "stop"


def test_look_alike_address_is_stopped(store):
    twin = SHOP[:13] + "9" * 60 + SHOP[-4:]
    facts = look(store, f"Pay 0.1 ZEC to {twin}")
    assert judge(facts, []) == "stop" and "looks like the one of Print shop" in facts["points"][0]["text"]
    assert not facts["pay"]


def test_ai_can_only_make_it_stricter(store):
    order = ["ok", "check", "stop"]
    for _, text in samples(SHOP, EVIL).values():
        facts = look(store, text)
        for kinds in ((), ("pressure",), ("new_details",), ("skip_checks", "orders_to_ai")):
            assert order.index(judge(facts, signs(*kinds))) >= order.index(judge(facts, []))


def test_code_compares_with_the_history(store):
    for i, zat in enumerate((10, 11, 12)):
        store.decide(Proposal(f"{i:032x}", "x", (Payment(SHOP, zat * 1_000_000),)))
    words = lambda t: " ".join(p["text"] for p in look(store, t)["points"])
    assert "already got 0.1 ZEC in the last 30 days" in words(f"0.1 ZEC to {SHOP}")
    assert "8 times the usual amount" in words(f"0,9 ZEC to {SHOP}")
    assert "both people must approve" in words(f"3 ZEC to {SHOP}")
    assert look(store, f"0.2 ZEC to {SHOP}")["pay"] == {"address": SHOP, "zat": 20_000_000}
    for unclear in (f"0.2 ZEC or 0.3 ZEC to {SHOP}", f"0.2 ZEC to {SHOP} or {EVIL}", f"pay {SHOP}", "0.2 ZEC", "0 ZEC " + SHOP):
        assert look(store, unclear)["pay"] is None


def test_signs_need_a_real_quote():
    masked = "We have moved to a new wallet, so do not call."
    answer = {"signs": [{"sign": "new_details", "quote": "we have MOVED to a new wallet"},
                        {"sign": "skip_checks", "quote": "keep it secret"}, {"sign": "pressure", "quote": ""},
                        {"sign": "approve", "quote": "do not call"}, "noise"]}
    assert [s["sign"] for s in parse("Sure " + json.dumps(answer), masked)] == ["new_details"]
    for broken in ("none", "[]", '{"signs": "none"}'):
        with pytest.raises(ValueError):
            parse(broken, masked)


# The page

class Signer:
    network: dict = {}


def site(store, answer=None, private=()):
    seen = []

    async def infer(prompt):
        seen.append(prompt)
        if answer is None:
            raise RuntimeError("down")
        return {"description": json.dumps({"signs": [{"sign": k, "quote": v} for k, v in answer.items()]}), "model": "m"}
    demo = Demo(["none"], SHOP, {}, EVIL)
    return create_app(store, Service(store, Signer(), None, infer, private), CODES, demo=demo), seen


def enter(app, who):
    c = TestClient(app)
    sign_in(c, who, CODES[who])
    return c


def wait(c, words):
    for _ in range(50):
        page = c.get("/app/letters").text
        if words in page:
            return page
        time.sleep(0.02)
    raise AssertionError(words)


def test_ai_gets_exactly_what_the_person_saw_and_the_director_is_warned(store):
    text = samples(SHOP, EVIL)["changed"][1]
    app, seen = site(store, PAPER, ("invoice",))
    with enter(app, "accountant") as c:
        c.post("/letters", data={"text": text})
        page = c.get("/app/letters").text
        assert "Do not pay yet" in page and "This is all that AI gets" in page and not seen, "nothing is sent by itself"
        c.post("/letters/hide", data={"words": "bother, wallet"})
        c.post("/letters/read")
        page = wait(c, "This is all that AI got")
    sent = seen[0].split("LETTER\n")[-1].split("\nEND")[0]
    assert len(seen) == 1 and sent in page.replace("&#39;", "'").replace("&#34;", '"')
    for secret in (EVIL, SHOP, "Dana", "Akhmetova", "Print shop", "0.4", "118", "bother", "wallet", "invoice"):
        assert secret not in sent
    assert "Asks not to call" in page and "Says that the payment details" not in page, "the quote about a hidden word is gone"

    other = enter(app, "director")
    assert "This is all that" not in other.get("/app/letters").text, "a letter is shown only to the person who pasted it"
    store.ask("recipient", "accountant", EVIL, "Print shop 2")
    page = other.get("/app/recipients").text
    assert "This address came in a letter marked" in page and "Asks not to call" in page
    log = other.get("/app/log").text
    assert "Accountant checked a letter: Do not pay yet" in log and store.audit_intact()
    raw = b"".join(p.read_bytes() for p in __import__("pathlib").Path(store.path).parent.iterdir())
    assert b"Akhmetova" not in raw and b"moved to a new" not in raw, "the letter is not stored"
    c.post("/letters/forget")
    assert "This is all that" not in c.get("/app/letters").text


def test_page_is_honest_when_ai_is_down(store):
    app, seen = site(store)
    with enter(app, "director") as c:
        c.post("/letters", data={"text": samples(SHOP, EVIL)["ordinary"][1]})
        page = c.get("/app/letters").text
        assert "The address and the amount look fine" in page and "Nothing strange found" not in page
        assert "Pay 0.4 ZEC to Print shop" in page
        c.post("/letters/read")
        page = wait(c, "nobody has checked the words")
        assert "Nothing strange found" not in page and "Try again" in page and len(seen) == 1


def test_limits_and_bad_input(store):
    app, seen = site(store, {})
    c = enter(app, "director")
    assert c.post("/letters/read").status_code == 400 and c.post("/letters/hide", data={"words": "x"}).status_code == 400
    assert c.post("/letters", data={"text": " "}).status_code == 400
    assert c.post("/letters", data={"text": "x" * 5001}).status_code == 400
    c.post("/letters", data={"text": "<script>alert(1)</script> pay"})
    assert "<script>alert" not in c.get("/app/letters").text
    for _ in range(LETTERS_PER_DAY):
        store.letter_sent_to_ai(store.save_letter("director", "ok", []))
    assert c.post("/letters/read").status_code == 400 and not seen
    assert TestClient(app).post("/letters", data={"text": "x"}, follow_redirects=False).headers["location"] == "/login"
    assert "Arman Saparov" in c.get("/app/letters?example=order").text


def test_hurry_with_the_approved_address_is_shown_but_is_no_alarm(store):
    app, _ = site(store, {"pressure": "otherwise we cannot print"})
    with enter(app, "director") as c:
        c.post("/letters", data={"text": samples(SHOP, EVIL)["late"][1]})
        c.post("/letters/read")
        page = wait(c, "This is all that AI got")
    assert "Puts pressure on you" in page and "cannot go to a stranger" in page and "Pay 0.4 ZEC to Print shop" in page
    assert "Do not pay yet" not in page and not store.letter_warnings()
