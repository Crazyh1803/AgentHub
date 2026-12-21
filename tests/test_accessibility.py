"""RV26: the keyboard and screen-reader basics every page keeps."""

import re

PAGES = ["/", "/search", "/settings", "/style"]


def test_every_page_starts_with_a_skip_link_to_a_focusable_main(client):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    for url in PAGES + ["/projects/1"]:
        page = client.get(url).text
        body = page.split("<body>", 1)[1]
        assert body.lstrip().startswith('<a class="skip-link" href="#main">Skip to main content</a>'), url
        assert '<main id="main" tabindex="-1">' in page, url
        assert len(re.findall(r"<h1[ >]", page)) == 1, url


def test_keyboard_focus_shows_and_phone_targets_are_big_enough(client):
    css = client.get("/static/base.css").text
    ring = css[css.rindex(":focus-visible {"):]
    assert "outline: 2px solid var(--accent)" in ring[:120]
    phone = css[css.rindex("@media (max-width: 700px)"):]
    assert "min-height: 44px" in phone and "a.button" in phone
    # Rules more specific than plain button / summary get the minimum too (Codex's RV26 review).
    assert ".play-menu > details > summary" in phone and ".title-bar .project-settings" in phone


def test_no_page_jumps_focus_past_the_skip_link(client):
    for url in PAGES:
        assert " autofocus" not in client.get(url).text, url


def test_images_have_alt_text_on_home(client):
    """Labels are checked in a browser (RV26): most fields sit inside their <label>."""
    page = client.get("/").text
    for img in re.findall(r"<img\b[^>]*>", page):
        assert "alt=" in img, img
