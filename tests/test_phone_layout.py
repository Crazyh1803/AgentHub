"""PA3: the phone layout's hooks and the home-screen manifest."""

import json
import re

from app import main
from app import core


def test_pages_link_the_manifest_and_have_the_menu_button(client):
    page = client.get("/").text
    assert '<link rel="manifest" href="/manifest.webmanifest">' in page
    assert 'class="button quiet menu-button"' in page and 'aria-controls="sidebar"' in page


def test_the_manifest_is_served_as_a_manifest(client):
    response = client.get("/manifest.webmanifest")
    assert response.headers["content-type"].startswith("application/manifest+json")
    manifest = json.loads(response.text)
    assert manifest["start_url"] == "/" and manifest["display"] == "standalone"


def test_header_links_home_with_the_logo(client):
    page = client.get("/").text
    header = page.split('<header class="header-shell">', 1)[1].split("</header>", 1)[0]
    logo = f"/static/icons/logo.png?v={core.ASSET_VERSION}"
    assert re.search(
        fr'<h1><a href="/"><img [^>]+src="{re.escape(logo)}" alt="Agent Hub"[^>]*></a></h1>',
        header,
    )
    response = client.get("/static/icons/logo.png")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content.startswith(b"\x89PNG\r\n\x1a\n")


def test_favicon_is_missing_when_the_file_is_absent(client, monkeypatch, tmp_path):
    monkeypatch.setattr(core, "WEB_DIR", tmp_path)
    assert client.get("/favicon.ico").status_code == 404


def test_every_icon_the_hub_names_is_served(client):
    manifest = client.get("/manifest.webmanifest").json()
    page = client.get("/").text
    assert f'<link rel="icon" href="/favicon.ico?v={core.ASSET_VERSION}" sizes="any">' in page
    links = re.findall(r'<link rel="(icon|apple-touch-icon)"([^>]*)>', page)
    assert sorted(rel for rel, _ in links) == ["apple-touch-icon", "icon", "icon"], links
    assert any(icon.get("purpose") == "maskable" for icon in manifest["icons"])
    declared = [(icon["src"], icon["sizes"]) for icon in manifest["icons"]]
    for _, attrs in links:
        sizes = re.search(r'sizes="([^"]+)"', attrs)
        src = re.search(r'href="([^"]+)"', attrs)[1]
        assert src.endswith(f"?v={core.ASSET_VERSION}"), src
        declared.append((src, sizes and sizes[1]))
    for src, sizes in declared:
        response = client.get(src)
        assert response.status_code == 200, src
        if sizes == "any":
            assert src.split("?", 1)[0] == "/favicon.ico"
            assert response.headers["content-type"] == "image/x-icon"
            assert response.content.startswith(b"\x00\x00\x01\x00")
            continue
        assert response.content.startswith(b"\x89PNG\r\n\x1a\n"), src
        width = int.from_bytes(response.content[16:20], "big")
        height = int.from_bytes(response.content[20:24], "big")
        assert sizes in (None, f"{width}x{height}"), (src, sizes, width, height)


def test_the_phone_css_has_no_raw_colours(client):
    css = client.get("/static/base.css").text
    phone = css[css.index("/* Phones (PA3)"):]
    assert "#" not in phone.replace("#usage", "") and "rgb" not in phone


def test_a_phone_never_starts_with_the_collapsed_strip(client):
    page = client.get("/").text
    assert 'matchMedia("(min-width: 701px)").matches' in page
    js = client.get("/static/sidebar.js").text
    assert 'if (open) document.documentElement.classList.remove("sidebar-collapsed")' in js


def test_toggle_menu_ignores_desktop_widths(client):
    js = client.get("/static/sidebar.js").text
    toggle = js.split("window.toggleMenu = function () {", 1)[1].split("};", 1)[0]
    assert 'matchMedia("(min-width: 701px)").matches' in toggle
    assert "return;" in toggle
