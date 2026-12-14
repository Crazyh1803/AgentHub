"""Persistent two-row header shell, full-width usage bar, and optional subheader slot."""

from contextlib import closing
from html.parser import HTMLParser
import re
from xml.etree.ElementTree import Element, SubElement

import pytest

from app import launch, main, planner, plans
from app.db import connect
from tests.conftest import uid


class _Page(HTMLParser):
    VOID_TAGS = set("area base br col embed hr img input link meta param source track wbr".split())

    def __init__(self, html):
        super().__init__()
        self.root = Element("document")
        self.stack = [self.root]
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        element = SubElement(self.stack[-1], tag, {key: value or "" for key, value in attrs})
        if tag not in self.VOID_TAGS:
            self.stack.append(element)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        element = self.stack[-1]
        if len(element):
            child = element[-1]
            child.tail = (child.tail or "") + data
        else:
            element.text = (element.text or "") + data


def _header(client, url, *, has_subheader):
    response = client.get(url)
    assert response.status_code == 200
    body = _Page(response.text).root.find("html/body")
    header_class = "page-header has-subheader" if has_subheader else "page-header"
    page_header = body.find(f"div[@class='{header_class}']")
    layout = body.find("div[@class='layout']")
    assert page_header is not None, url
    assert layout is not None, url
    children = list(body)
    assert children.index(page_header) < children.index(layout)
    shell = page_header[0]
    assert shell.tag == "header"
    assert shell.get("class") == "header-shell"

    slots = [("div", "header-brand"), ("div", "usage")]
    if has_subheader:
        slots.append(("div", "subheader"))
    slots.append(("div", "header-utility"))
    assert [(slot.tag, slot.get("class") or slot.get("id")) for slot in shell] == slots
    brand, usage = shell[:2]
    home_link = brand.find("h1/a")
    assert home_link.get("href") == "/"
    logo = home_link.find("img[@class='header-logo']")
    assert logo.get("src") == f"/static/icons/logo.png?v={main.ASSET_VERSION}"
    assert logo.get("alt") == "Agent Hub"
    assert (logo.get("width"), logo.get("height")) == ("448", "500")
    assert usage.attrib == {
        "id": "usage", "hx-get": "/usage", "hx-trigger": "load", "hx-swap": "outerHTML",
    }
    assert body.findall(".//*[@id='usage']") == [usage]
    assert body.findall(".//*[@class='subheader']") == ([shell[2]] if has_subheader else [])
    assert shell[-1].find("a[@class='button quiet settings-link']") is not None
    return page_header, shell, layout


def test_persistent_header_holds_brand_usage_utility_and_disk_banner_above_layout(client, monkeypatch):
    monkeypatch.setattr(main, "_disk_low", lambda: "Low disk space.")
    page_header, shell, layout = _header(client, "/", has_subheader=True)
    utility = shell[-1]
    menu = utility.find("button[@class='button quiet menu-button']")
    assert menu.get("aria-controls") == "sidebar"
    assert menu.get("aria-expanded") == "false"
    assert utility.find("a[@class='button quiet settings-link']").get("href") == "/settings"

    banner = page_header.find("p[@class='disk-low-banner']")
    assert list(page_header) == [shell, banner]
    assert banner.get("role") == "status"
    assert banner.text.strip() == "Low disk space."
    assert layout.find(".//*[@class='disk-low-banner']") is None


def test_home_puts_squirrel_bar_in_subheader_and_keeps_htmx_wiring(client):
    page_header, shell, layout = _header(client, "/", has_subheader=True)
    form = shell.find("div[@class='subheader']/form[@class='squirrel']")
    assert form.attrib == {
        "class": "squirrel",
        "hx-post": "/squirrel",
        "hx-target": "#workbench",
        "hx-swap": "outerHTML",
        "hx-on:squirrel-saved": "this.reset()",
    }
    field = form.find(".//input[@id='squirrel-text']")
    assert field.get("name") == "text"
    assert field.get("type") == "text"
    assert field.get("maxlength") == "4000"
    assert "required" in field.attrib
    assert form.find("label[@for='squirrel-text']") is not None
    assert form.find(".//button[@type='submit']") is not None
    assert page_header.find(".//*[@id='workbench']") is None
    assert layout.find(".//form[@class='squirrel']") is None
    assert layout.find(".//section[@id='workbench']") is not None


@pytest.mark.parametrize("agent_available", [True, False], ids=["agents-up", "agent-down"])
def test_project_page_puts_title_bar_in_subheader(client, settings, monkeypatch, agent_available):
    client.post("/projects", data={"name": "My Game", "type": "game"})
    project_uid = uid(1)
    monkeypatch.setattr(main, "health", {"claude_code": True, "codex": agent_available})
    monkeypatch.setattr(
        main,
        "_play_choices",
        lambda project: [
            launch.Choice(key="web", label="Open & play <web>", url="/play"),
            launch.Choice(key="windows:make", label="Make Windows app"),
        ],
    )

    _, shell, layout = _header(client, f"/projects/{project_uid}", has_subheader=True)
    subheader, utility = shell[2:]
    title_bar = subheader.find("section[@class='panel title-bar']")
    info, actions = list(title_bar)
    assert info.get("class") == "title-bar-info"
    assert info.findtext("h2").strip() == "My Game"
    meta = info.findtext("h2/span[@class='muted title-bar-meta']")
    assert "game" in meta and "parked" in meta
    assert info.findtext("p[@class='muted folder']/code") == str(settings.projects_root / "My Game")

    assert actions.get("class") == "actions"
    menu = actions.find("div[@class='play-menu']")
    play, build = menu.findall("details")
    assert play.findtext("summary") == "▶ Play"
    assert play.findtext(".//a[@href='/play']") == "Open & play <web>"
    assert build.findtext("summary") == "⚒ Build"
    assert build.find(".//button[@hx-target='#make-panel'][@hx-indicator='#make-asking']") is not None
    for element_id in ("play-status", "make-asking", "make-panel"):
        assert menu.find(f"*[@id='{element_id}']") is not None

    gear = actions.find("a[@class='button quiet project-settings']")
    assert gear.get("aria-label") == "Project settings"
    assert gear.get("href") == f"/settings?tab=project&project={project_uid}"
    global_settings = utility.find("a[@class='button quiet settings-link']")
    assert global_settings.text.strip() == "⚙ Settings"
    assert global_settings.get("href") == f"/settings?project={project_uid}"
    assert subheader.find(".//a[@class='button quiet settings-link']") is None
    assert utility.find(".//a[@class='button quiet project-settings']") is None
    badge = global_settings.find("span[@class='badge']")
    if agent_available:
        assert badge is None
    else:
        assert badge.text == "1 agent down"
    assert layout.find(".//section[@class='panel title-bar']") is None


def test_usage_fragment_and_gauges_hooks_stay_intact(client):
    panel = client.get("/usage").text
    assert '<div id="usage" class="usage" hx-get="/usage" hx-trigger="every 60s" hx-swap="outerHTML">' in panel
    assert 'class="usage-data"' in panel
    assert 'hx-post="/usage/refresh" hx-target="#usage" hx-swap="outerHTML"' in panel

    js = client.get("/static/gauges/gauges.js").text
    assert 'document.getElementById("usage")' in js
    assert 'querySelector(".usage-data")' in js
    assert 'querySelectorAll(".usage-agent")' in js


def test_other_pages_render_cleanly_without_subheader(client, settings):
    client.post("/projects", data={"name": "Alpha", "type": "game"})
    with closing(connect(settings.db_path)) as conn:
        task_id = conn.execute(
            "INSERT INTO tasks (project_id, title, type, status, created_at) "
            "VALUES (1, 'Check layout', 'code', 'done', '2026-12-14T00:00:00+00:00')"
        ).lastrowid
        run_id = conn.execute(
            "INSERT INTO runs (task_id, agent, started_at, finished_at, duration_s, exit_code) "
            "VALUES (?, 'codex', '2026-12-14T00:00:00+00:00', '2026-12-14T00:00:05+00:00', 5.0, 0)",
            (task_id,),
        ).lastrowid
        conn.commit()

    folder = settings.projects_root / "Alpha"
    plan = plans.new_plan(
        "Move header bars",
        [planner.Step(number=1, title="Edit templates", worker="agent", input="Update base.html",
                      reason="code", after=(), file=None, task_type="code", verdict=planner.OK)],
        {"agent": "claude_code", "model": "haiku"},
    )
    plans.write_plan(folder, run_id, plan)
    assert plans.read_plan(folder, run_id) is not None

    for url in ("/settings", f"/runs/{run_id}", f"/projects/{uid(1)}/plans/{run_id}"):
        _header(client, url, has_subheader=False)


def test_header_css_defines_compact_and_two_row_grids_using_theme_colors(client):
    css = client.get("/static/base.css").text
    header_css = css[css.index(".page-header {"):css.index(".health {")]

    compact_grid = header_css.split(".header-shell {", 1)[1].split("}", 1)[0]
    assert "display: grid;" in compact_grid
    assert 'grid-template-areas: "brand usage utility";' in compact_grid
    two_row_grid = header_css.split(".page-header.has-subheader .header-shell {", 1)[1].split("}", 1)[0]
    assert re.search(r'grid-template-areas:\s*"brand usage usage"\s*"brand subheader utility";', two_row_grid)
    assert "grid-area: brand;" in header_css
    assert "grid-area: subheader;" in header_css
    assert "grid-area: utility;" in header_css
    assert "aspect-ratio: 448 / 500;" in header_css

    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", header_css)
    assert not re.search(r"\b(?:rgba?|hsla?)\s*\(", header_css)

    usage_css = css[css.index("#usage {"):css.index(".usage {")]
    assert "grid-area: usage;" in usage_css
    assert "contain: inline-size;" in usage_css

    play_css = css[css.index("/* The project's Play menu"):css.index("/* Settings (v0.4 L3)")]
    title_css = css[css.index("/* The project page (v0.4 L4)"):css.index(".tab-group > nav.tabs")]
    for block in (play_css, title_css):
        assert not re.search(r"#[0-9a-fA-F]{3,8}\b", block)
        assert not re.search(r"\b(?:rgba?|hsla?)\s*\(", block)

    assert ".play-menu > details > summary" in play_css
    assert ".title-bar-info" in title_css
    assert ".title-bar .project-settings" in title_css
    assert ".title-bar .play-menu:has(details[open], #play-status:not(:empty), #make-asking.htmx-request, #make-panel:not(:empty))" in css

    assert "@media (width > 48rem) and (width > 700px) and (min-height: 30rem)" in css


@pytest.mark.parametrize("theme", ["comfy", "hackers"])
def test_theme_stylesheets_only_declare_root_custom_properties(client, theme):
    response = client.get(f"/themes/{theme}.css")
    assert response.status_code == 200
    # Mask strings so semicolons and braces inside values are not delimiters.
    comments_or_strings = r"""/\*.*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'"""
    css = re.sub(comments_or_strings, lambda match: " " if match[0].startswith("/*") else '""',
                 response.text, flags=re.DOTALL)
    root_rule = r":root\s*\{([^{}]*)\}"
    blocks = re.findall(root_rule, css)
    assert blocks and not re.sub(root_rule, "", css).strip(), f"{theme}.css must only contain :root rules"
    for block in blocks:
        for declaration in block.strip().removesuffix(";").split(";"):
            assert re.fullmatch(r"\s*--[\w-]+\s*:\s*\S.*", declaration, flags=re.DOTALL), declaration
