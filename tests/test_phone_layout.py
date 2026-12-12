"""PA3: the phone layout's hooks and the home-screen manifest."""

import json
import re


def test_pages_link_the_manifest_and_have_the_menu_button(client):
    page = client.get("/").text
    assert '<link rel="manifest" href="/manifest.webmanifest">' in page
    assert 'class="button quiet menu-button"' in page and 'aria-controls="sidebar"' in page


def test_the_manifest_is_served_as_a_manifest(client):
    response = client.get("/manifest.webmanifest")
    assert response.headers["content-type"].startswith("application/manifest+json")
    manifest = json.loads(response.text)
    assert manifest["start_url"] == "/" and manifest["display"] == "standalone"


def test_every_icon_the_hub_names_is_served(client):
    manifest = client.get("/manifest.webmanifest").json()
    page = client.get("/").text
    linked = re.findall(r'<link rel="(?:icon|apple-touch-icon)"[^>]*href="([^"]+)"', page)
    assert len(linked) == 2, linked
    sources = [icon["src"] for icon in manifest["icons"]] + linked
    assert any(icon.get("purpose") == "maskable" for icon in manifest["icons"])
    for src in sources:
        assert client.get(src).headers["content-type"] == "image/png", src


def test_the_phone_css_has_no_raw_colours(client):
    css = client.get("/static/base.css").text
    phone = css[css.index("/* Phones (PA3)"):]
    assert "#" not in phone.replace("#usage", "") and "rgb" not in phone


def test_a_phone_never_starts_with_the_collapsed_strip(client):
    page = client.get("/").text
    assert 'matchMedia("(min-width: 701px)").matches' in page
    js = client.get("/static/sidebar.js").text
    assert 'if (open) document.documentElement.classList.remove("sidebar-collapsed")' in js
