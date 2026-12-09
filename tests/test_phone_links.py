"""PA2: the hub_url setting and links to hub pages."""

from app import main
from app.phone.links import plan_link, project_link, run_link
from app.settings import clean_hub_url, load_settings, save_hub_url


def test_links_need_a_hub_url():
    assert run_link("", 7) is None and plan_link("", "ab" * 16, 2) is None and project_link("", "ab" * 16) is None
    base = "https://laptop.example.ts.net"
    assert run_link(base, 7) == "https://laptop.example.ts.net/runs/7"
    uid = "ab" * 16
    assert plan_link(base + "/", uid, 2) == f"https://laptop.example.ts.net/projects/{uid}/plans/2"
    assert project_link(base, uid) == f"https://laptop.example.ts.net/projects/{uid}"
    assert plan_link(base, None, 2) is None      # no uid, no link


def test_clean_hub_url_takes_an_address_only():
    assert clean_hub_url("  https://laptop.example.ts.net/ ") == ("https://laptop.example.ts.net", None)
    assert clean_hub_url("http://100.64.0.1:8000") == ("http://100.64.0.1:8000", None)
    assert clean_hub_url("") == ("", None)
    for bad in ("laptop.ts.net", "ftp://x", "https://x/runs", "https://x?a=1", "https://me@x", 'https://x"y',
                "https://x:99999", "https://x:abc", "https://x\\y", "https://x y", "https://[::1",
                "https://x?", "https://x\x00y", "https://x\ty"):
        url, error = clean_hub_url(bad)
        assert url == "" and error, bad


def test_save_hub_url_keeps_comments(tmp_path):
    path = tmp_path / "settings.yaml"
    path.write_text('projects_root: p\ndb_path: d\ndefault_theme: comfy\n'
                    'hub_url: ""   # for phone links\n', encoding="utf-8")
    save_hub_url("https://laptop.example.ts.net", path)
    assert "# for phone links" in path.read_text(encoding="utf-8")
    assert load_settings(path, tmp_path).hub_url == "https://laptop.example.ts.net"
    save_hub_url("", path)
    assert load_settings(path, tmp_path).hub_url == ""


def test_settings_page_saves_and_shows_the_address(client):
    response = client.post("/settings/hub-url", data={"url": "https://laptop.example.ts.net/"})
    assert "Saved." in response.text
    assert main.hub_url() == "https://laptop.example.ts.net"
    assert 'value="https://laptop.example.ts.net"' in client.get("/settings").text
    response = client.post("/settings/hub-url", data={"url": "not an address"})
    assert "Give the address only" in response.text
    assert main.hub_url() == "https://laptop.example.ts.net"


def test_save_over_an_empty_entry_with_a_comment_keeps_valid_yaml(tmp_path):
    path = tmp_path / "settings.yaml"
    path.write_text("projects_root: p\ndb_path: d\ndefault_theme: comfy\n"
                    "hub_url:   # for phone links\nclose_with_browser: true\n", encoding="utf-8")
    save_hub_url("https://laptop.example.ts.net", path)
    text = path.read_text(encoding="utf-8")
    assert 'hub_url: "https://laptop.example.ts.net" # for phone links' in text
    assert load_settings(path, tmp_path).hub_url == "https://laptop.example.ts.net"
    assert load_settings(path, tmp_path).close_with_browser is True


def test_a_default_port_is_dropped_so_it_matches_the_browsers_origin():
    assert clean_hub_url("https://laptop.example.ts.net:443") == ("https://laptop.example.ts.net", None)
    assert clean_hub_url("http://100.64.0.1:80/") == ("http://100.64.0.1", None)
    assert clean_hub_url("https://x.ts.net:8443") == ("https://x.ts.net:8443", None)
