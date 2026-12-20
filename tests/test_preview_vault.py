import time

from fastapi.testclient import TestClient
from scripts import studio_local


def test_preview(tmp_path, monkeypatch):
    monkeypatch.setattr(studio_local, "ROOT", tmp_path)
    monkeypatch.delenv("STUDIO_ENV_FILE", raising=False)
    app = studio_local.local_app(simulate=True)
    d, a = TestClient(app, base_url="http://127.0.0.1:8011"), TestClient(app, base_url="http://127.0.0.1:8011")
    for c, name in ((d, "director"), (a, "accountant")):
        assert c.post("/demo/enter/" + name).status_code == 200
        for page in ("overview", "payments", "demo", "letters", "analysis", "pay", "rules", "recipients", "log"):
            assert "Simulated vault" in c.get("/app/" + page).text
    assert "AI Policy Studio" in d.get("/policies").text
    for rid, (label, address) in enumerate((("Print shop","udemo1printshop00000000001"),
                                             ("ThirdKey fee","udemo1thirdkeyfee0000000003")), 1):
        assert d.post("/recipients", data=dict(address=address,label=label)).status_code == 200
        assert a.post(f"/requests/{rid}/confirm").status_code == 200
    d.post("/demo/clock")

    def wait(page):
        for _ in range(60):
            result = d.get(page).text
            if "data-busy" not in result:
                return result
            time.sleep(.05)
        raise AssertionError("scenario timed out")

    for action in ("fee", "invoice", "together", "newaddress", "split", "injection"):
        assert d.post("/demo/run/" + action).status_code == 200
        page = wait("/app/demo")
        assert ("Simulated transfer" if action in ("fee", "invoice", "together", "split") else "Stopped.") in page
    payments = d.get("/app/payments").text
    assert "Signed by ThirdKey 4" in payments
    assert "Paid 5" in payments
    d.post("/demo/pay", data={"address":"udemo1printshop00000000001", "amount":"3"})
    wait("/app/pay")
    import re
    action = re.search(r'action="(/demo/payments/[^/]+/approve)"', a.get("/app/pay").text)[1]
    assert a.post(action).status_code == 200
    assert "Simulated transfer" in wait("/app/pay")
