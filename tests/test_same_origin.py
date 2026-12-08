"""PA2: state-changing requests from another site are refused."""

from app import main

FORM = {"url": ""}           # an ordinary, harmless POST: clears the phone address


def test_a_post_without_origin_passes(client):
    assert client.post("/settings/hub-url", data=FORM).status_code == 200


def test_a_same_origin_post_passes(client):
    headers = {"Origin": "http://testserver", "HX-Request": "true"}
    assert client.post("/settings/hub-url", data=FORM, headers=headers).status_code == 200


def test_a_cross_site_post_is_refused(client):
    response = client.post("/settings/hub-url", data=FORM, headers={"Origin": "https://evil.example"})
    assert response.status_code == 403
    assert "another site" in response.text


def test_a_null_origin_or_cross_site_fetch_is_refused(client):
    assert client.post("/settings/hub-url", data=FORM, headers={"Origin": "null"}).status_code == 403
    response = client.post("/settings/hub-url", data=FORM, headers={"Sec-Fetch-Site": "cross-site"})
    assert response.status_code == 403


def test_another_port_on_the_same_machine_is_another_site(client):
    response = client.post("/settings/hub-url", data=FORM, headers={"Origin": "http://testserver:8188"})
    assert response.status_code == 403


def test_the_hub_url_host_is_accepted_even_when_host_differs(client, monkeypatch):
    monkeypatch.setattr(main, "hub_url", lambda: "https://laptop.example.ts.net")
    headers = {"Origin": "https://laptop.example.ts.net"}
    assert client.post("/settings/hub-url", data=FORM, headers=headers).status_code == 200


def test_reading_is_never_refused(client):
    assert client.get("/settings", headers={"Origin": "https://evil.example"}).status_code == 200
