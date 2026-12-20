import pytest
from fastapi.testclient import TestClient

from thirdkey.policy import Fee, Limits, Payment, Proposal
from thirdkey.service import Service
from thirdkey.store import Store
from thirdkey.web import create_app

CODES = {"director": "director-code-1", "accountant": "accountant-code-2"}


@pytest.fixture
def world(tmp_path):
    store = Store(tmp_path / "k.sqlite", Limits(100, 150, 400, 150, 10), cooldown=0)
    app = create_app(store, Service(store, None, None), CODES)

    def person(who):
        c = TestClient(app)
        assert c.post("/login", data={"code": CODES[who]}).status_code == 200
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
    assert c.post("/login", data={"code": "wrong"}).status_code == 403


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
    assert "AI review is off" in person("director").get("/app/overview").text
    c = TestClient(create_app(store, Service(store, None, lambda prompt: None), CODES))
    c.post("/login", data={"code": CODES["director"]})
    page = c.get("/app/overview").text
    assert "Latest payments" in page and "AI review is off" not in page


def test_panel_shows_the_fee_and_asks_for_its_address(tmp_path):
    store = Store(tmp_path / "f.sqlite", Limits(100, 150, 400, 150, 10), cooldown=0, fee=Fee("u1fee", 5, 30))
    c = TestClient(create_app(store, Service(store, None, None), CODES))
    c.post("/login", data={"code": CODES["director"]})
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
