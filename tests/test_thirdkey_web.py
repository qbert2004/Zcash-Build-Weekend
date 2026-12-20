import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from tests.signin import sign_in
from thirdkey.policy import Fee, Limits, Payment, Proposal
from thirdkey.service import Service
from thirdkey.store import NotAllowed, Store
from thirdkey.web import SESSION_SECONDS, create_app

CODES = {"director": "director-code-1", "accountant": "accountant-code-2"}


@pytest.fixture
def world(tmp_path):
    store = Store(tmp_path / "k.sqlite", Limits(100, 150, 400, 150, 10), cooldown=0)
    app = create_app(store, Service(store, None, None), CODES)

    def person(who):
        c = TestClient(app)
        assert sign_in(c, who, CODES[who])
        return c
    return store, app, person


def test_stranger_sees_and_changes_nothing(world):
    store, app, _ = world
    c = TestClient(app)
    assert "The third key can’t" in c.get("/").text
    assert c.get("/app/overview", follow_redirects=False).headers["location"] == "/login"
    assert c.get("/app/overview", headers={"X-Part": "1"}).status_code == 401
    c.post("/freeze")
    assert not store.frozen()
    assert c.post("/start", data={"person": "director", "code": "wrong", "password": "x" * 12,
                                  "again": "x" * 12}).status_code == 403
    assert not store.has_password("director")


def test_recipient_needs_both_people(world):
    store, _, person = world
    accountant, director = person("accountant"), person("director")
    accountant.post("/recipients", data={"address": "u1good", "label": "Supplier"})
    assert accountant.post("/requests/1/confirm").status_code == 400
    assert store.snapshot()["recipients"] == []
    director.post("/requests/1/confirm")
    assert [r["label"] for r in store.snapshot()["recipients"]] == ["Supplier"]


def test_freeze_by_one_unfreeze_by_two(world):
    store, _, person = world
    accountant, director = person("accountant"), person("director")
    accountant.post("/freeze")
    assert store.frozen()
    accountant.post("/unfreeze")
    assert store.frozen()
    director.post("/requests/1/confirm")
    assert not store.frozen()


def test_memo_is_escaped(world):
    store, _, person = world
    store.decide(Proposal("a" * 32, "x", (Payment("evil", 5, "<script>alert(1)</script>"),)))
    page = person("director").get("/app/payments").text
    assert "<script>alert(1)" not in page and "&lt;script&gt;" in page


def test_panel_says_when_ai_review_is_off(world):
    store, _, person = world
    assert "Only the coded rules decide" in person("director").get("/app/overview").text
    c = TestClient(create_app(store, Service(store, None, lambda prompt: None), CODES))
    sign_in(c, "director", CODES["director"])
    page = c.get("/app/overview").text
    assert "Latest payments" in page and "Only the coded rules decide" not in page


def test_panel_shows_the_fee_and_asks_for_its_address(tmp_path):
    store = Store(tmp_path / "f.sqlite", Limits(100, 150, 400, 150, 10), cooldown=0, fee=Fee("u1fee", 5, 30))
    c = TestClient(create_app(store, Service(store, None, None), CODES))
    sign_in(c, "director", CODES["director"])
    page = c.get("/app/rules").text
    assert "Due now" in page and "Ask to approve this address" in page
    c.post("/recipients", data={"address": "u1fee", "label": "ThirdKey fee"})
    assert "Ask to approve this address" not in c.get("/app/rules").text
    store.credit_fees([Proposal("a" * 32, "x", (Payment("u1fee", 5),))])
    assert "Paid until" in c.get("/app/rules").text


def test_every_page_opens_and_the_part_is_only_the_changing_piece(world):
    store, _, person = world
    store.decide(Proposal("a" * 32, "x", (Payment("evil", 5, "memo"),)))
    store.freeze("director")
    c = person("director")
    for page in ("overview", "payments", "recipients", "rules", "log"):
        full, part = c.get(f"/app/{page}"), c.get(f"/app/{page}", headers={"X-Part": "1"})
        assert full.status_code == part.status_code == 200 and "<html" in full.text and "<html" not in part.text
        assert "Key frozen" in part.text
    assert "Director froze the key" in c.get("/app/log").text
    assert "Nothing here yet" in c.get("/app/payments?show=signed").text


def test_error_is_shown_on_the_page_the_form_came_from(world):
    _, _, person = world
    c = person("accountant")
    at = {"referer": "http://testserver/app/recipients"}
    c.post("/recipients", data={"address": "u1good", "label": "Supplier"}, headers=at)
    page = c.post("/requests/1/confirm", headers=at)
    assert page.status_code == 400 and "A different person must confirm" in page.text and "Add a recipient" in page.text


def test_foreign_host_name_is_rejected(world):
    _, app, _ = world
    assert TestClient(app, base_url="http://evil.example").get("/").status_code == 400


def test_order_from_another_site_is_rejected(world):
    store, _, person = world
    c = person("director")
    for origin in ("http://evil.example", "http://testserver:3000", "null"):
        assert c.post("/freeze", headers={"origin": origin}).status_code == 403
    assert not store.frozen()
    c.post("/freeze", headers={"origin": "http://testserver"})
    assert store.frozen()


def test_pages_cannot_be_framed_cached_or_run_foreign_scripts(world):
    _, _, person = world
    c = person("director")
    for path in ("/", "/login", "/app/overview"):
        r = c.get(path)
        assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
        assert r.headers["x-frame-options"] == "DENY" and r.headers["cache-control"] == "no-store"
        assert " style=" not in r.text and "<script>" not in r.text and " onclick" not in r.text


def test_session_ends_on_the_server_too(world, monkeypatch):
    _, _, person = world
    c = person("director")
    assert c.get("/app/overview", headers={"X-Part": "1"}).status_code == 200
    later = time.monotonic() + SESSION_SECONDS + 1
    monkeypatch.setattr("thirdkey.web.time.monotonic", lambda: later)
    assert c.get("/app/overview", headers={"X-Part": "1"}).status_code == 401


def test_password_cannot_be_guessed_in_parallel(world):
    _, app, person = world
    person("director")
    start = time.monotonic()
    with ThreadPoolExecutor(3) as pool:
        with TestClient(app) as c:
            codes = list(pool.map(lambda i: c.post(
                "/login", data={"person": "director", "password": f"guess-{i}"}).status_code, range(3)))
    assert codes == [403] * 3 and time.monotonic() - start >= 3


def test_request_can_be_declined_and_recipient_removed(world):
    store, _, person = world
    accountant, director = person("accountant"), person("director")
    accountant.post("/recipients", data={"address": "u1evil", "label": "New supplier"})
    director.post("/requests/1/decline")
    assert store.snapshot()["requests"] == [] and store.snapshot()["recipients"] == []
    accountant.post("/recipients", data={"address": "u1good", "label": "Supplier"})
    rid = store.snapshot()["requests"][0]["id"]
    director.post(f"/requests/{rid}/confirm")
    accountant.post("/recipients/remove", data={"address": "u1good"})
    assert store.snapshot()["recipients"] == []
    log = director.get("/app/log").text
    assert "Director declined to add New supplier" in log and "Accountant removed Supplier" in log


def test_second_person_cannot_be_tricked_by_the_name(world):
    store, _, _ = world
    store.confirm(store.ask("recipient", "director", "u1good", "Print shop"), "accountant")
    for address, label in [("u1evil", "print SHOP"), ("u1evil", "Shop \u202eevil"), ("u1 evil", "Shop"), ("u1<b>", "Shop")]:
        with pytest.raises(NotAllowed):
            store.ask("recipient", "accountant", address, label)
    store.ask("recipient", "accountant", "u1new", "Shop")
    with pytest.raises(NotAllowed):
        store.ask("recipient", "accountant", "u1new", "Shop again")
    for i in range(19):
        store.ask("recipient", "accountant", f"u1x{i}", f"Shop {i}")
    with pytest.raises(NotAllowed):
        store.ask("recipient", "accountant", "u1last", "Last")


def test_each_person_has_an_own_password(world):
    store, app, _ = world
    c, secret = TestClient(app), "my own long secret"
    first = {"person": "director", "code": CODES["director"], "password": secret, "again": secret}
    assert c.post("/login", data={"person": "director", "password": CODES["director"]}).status_code == 403
    assert "not the same" in c.post("/start", data={**first, "again": "another"}).text
    assert "at least" in c.post("/start", data={**first, "password": "short", "again": "short"}).text
    assert c.post("/start", data={**first, "person": "accountant"}).status_code == 403, "the code of the other person"
    assert c.post("/start", data={**first, "person": "thief"}).status_code == 400
    assert c.post("/start", data=first).url.path == "/app/overview"
    assert "already has a password" in TestClient(app).post("/start", data={**first, "password": "x" * 12, "again": "x" * 12}).text
    for person, password in (("director", CODES["director"]), ("accountant", secret), ("director", "wrong"), ("", secret)):
        other = TestClient(app)
        assert other.post("/login", data={"person": person, "password": password}).status_code == 403
        assert other.get("/app/overview", follow_redirects=False).status_code == 303
    assert TestClient(app).post("/login", data={"person": "director", "password": secret}).url.path == "/app/overview"
    with open(store.path, "rb") as f:
        assert secret.encode() not in f.read()
    assert [e["event"] for e in store.audit()] == ["signed_in", "password_created"] and store.audit_intact()


def test_request_is_announced_to_the_other_person_on_every_page(world):
    _, _, person = world
    accountant, director = person("accountant"), person("director")
    accountant.post("/recipients", data={"address": "u1good", "label": "Supplier"})
    assert "Accountant is waiting for you" in director.get("/app/rules").text
    assert "is waiting for you" not in accountant.get("/app/rules").text
    director.post("/requests/1/confirm")
    assert "is waiting for you" not in director.get("/app/rules").text
