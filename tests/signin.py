"""The first visit of a person: the code from the settings, then an own password."""


def sign_in(client, who, code="", password="correct horse battery"):
    r = client.post("/start", data={"person": who, "code": code, "password": password, "again": password})
    if r.status_code == 400:
        r = client.post("/login", data={"person": who, "password": password})
    assert r.status_code == 200, r.text
    return r
