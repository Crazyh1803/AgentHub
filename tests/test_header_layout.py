"""Persistent two-row header shell, full-width usage bar, and optional subheader slot."""

from contextlib import closing
from pathlib import Path
import re

from app import launch, main, planner, plans
from app.db import connect
from tests.conftest import uid


def _split_shell(page: str) -> tuple[str, str, str, str]:
    """Return (page_header_tag, page_header_html, header_shell_html, content_html)."""
    header_part, rest = page.split('<div class="layout">', 1)
    match = re.search(r'<div class="(page-header[^"]*)">', header_part)
    assert match is not None
    page_header_class = match.group(1)
    page_header = header_part[match.end():]
    header_shell = page_header.split('<header class="header-shell">', 1)[1].split("</header>", 1)[0]
    content = rest.split('<div class="content">', 1)[1]
    return page_header_class, page_header, header_shell, content


def test_persistent_header_holds_brand_usage_utility_and_disk_banner_above_layout(client, monkeypatch):
    monkeypatch.setattr(main, "_disk_low", lambda: "Low disk space.")
    page = client.get("/").text
    page_header_class, page_header, header_shell, content = _split_shell(page)

    assert page_header_class == "page-header has-subheader"
    brand = header_shell.split('<div class="header-brand">', 1)[1].split("</div>", 1)[0]
    assert 'class="header-logo"' in brand
    assert 'width="448" height="500"' in brand

    usage_snippet = '<div id="usage" hx-get="/usage" hx-trigger="load" hx-swap="outerHTML"></div>'
    assert usage_snippet in header_shell
    assert 'id="usage"' not in content

    utility = header_shell.split('<div class="header-utility">', 1)[1].split("</div>", 1)[0]
    assert 'class="button quiet menu-button"' in utility
    assert 'aria-controls="sidebar"' in utility
    assert 'aria-expanded="false"' in utility
    assert 'class="button quiet settings-link"' in utility
    assert '1 agent down' in utility
    assert 'id="usage"' not in utility

    brand_pos = header_shell.index('<div class="header-brand">')
    usage_pos = header_shell.index(usage_snippet)
    subheader_pos = header_shell.index('<div class="subheader">')
    utility_pos = header_shell.index('<div class="header-utility">')
    assert brand_pos < usage_pos < subheader_pos < utility_pos

    assert '<p class="disk-low-banner" role="status">Low disk space.' in page_header
    assert page_header.index("</header>") < page_header.index('class="disk-low-banner"')
    assert 'class="disk-low-banner"' not in content


def test_home_puts_squirrel_bar_in_subheader_and_keeps_htmx_wiring(client):
    page = client.get("/").text
    page_header_class, _, header_shell, content = _split_shell(page)

    assert page_header_class == "page-header has-subheader"
    assert '<div class="subheader">' in header_shell
    subheader = header_shell.split('<div class="subheader">', 1)[1].split('<div class="header-utility">', 1)[0]
    assert 'class="squirrel"' in subheader
    assert 'hx-post="/squirrel"' in subheader
    assert 'hx-target="#workbench"' in subheader
    assert 'hx-swap="outerHTML"' in subheader
    assert 'hx-on:squirrel-saved="this.reset()"' in subheader

    assert 'class="squirrel"' not in content
    assert '<section id="workbench"' in content


def test_project_page_puts_title_bar_in_subheader(client, settings, monkeypatch):
    client.post("/projects", data={"name": "My Game", "type": "game"})
    monkeypatch.setattr(
        main,
        "_play_choices",
        lambda project: [
            launch.Choice(key="web", label="Open & play <web>", url="/play"),
            launch.Choice(key="windows:make", label="Make Windows app"),
        ],
    )

    page = client.get("/projects/1").text
    page_header_class, _, header_shell, content = _split_shell(page)

    assert page_header_class == "page-header has-subheader"
    assert '<div class="subheader">' in header_shell
    subheader = header_shell.split('<div class="subheader">', 1)[1].split('<div class="header-utility">', 1)[0]
    assert '<section class="panel title-bar">' in subheader
    assert '<div class="title-bar-info">' in subheader
    assert "My Game" in subheader
    assert 'class="muted title-bar-meta"' in subheader
    assert 'class="play-menu"' in subheader
    assert "&#9654; Play" in subheader
    assert "Open &amp; play &lt;web&gt;" in subheader
    assert "&#9874; Build" in subheader
    assert 'id="play-status"' in subheader
    assert 'id="make-asking"' in subheader
    assert 'id="make-panel"' in subheader
    assert 'class="button quiet project-settings"' in subheader
    assert 'aria-label="Project settings"' in subheader
    assert f'/settings?tab=project&amp;project={uid(1)}' in subheader
    expected_path = str(settings.projects_root / "My Game")
    assert f'<p class="muted folder"><code>{expected_path}</code></p>' in subheader
    assert subheader.index('<div class="title-bar-info">') < subheader.index('<div class="actions">')

    utility = header_shell.split('<div class="header-utility">', 1)[1].split("</div>", 1)[0]
    assert f'href="/settings?project={uid(1)}"' in utility
    assert "project-settings" not in utility

    assert "title-bar" not in content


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

    folder = Path(settings.projects_root) / "Alpha"
    plan = plans.new_plan(
        "Move header bars",
        [planner.Step(number=1, title="Edit templates", worker="agent", input="Update base.html",
                      reason="code", after=(), file=None, task_type="code", verdict=planner.OK)],
        {"agent": "claude_code", "model": "haiku"},
    )
    plans.write_plan(folder, run_id, plan)
    assert plans.read_plan(folder, run_id) is not None

    for url in ("/settings", f"/runs/{run_id}", f"/projects/1/plans/{run_id}"):
        response = client.get(url)
        assert response.status_code == 200, url
        page_header_class, page_header, header_shell, content = _split_shell(response.text)
        assert page_header_class == "page-header", url
        assert 'id="usage"' in header_shell, url
        assert 'class="header-utility"' in header_shell, url
        assert 'class="button quiet settings-link"' in header_shell, url
        assert 'id="usage"' not in content, url
        assert 'class="subheader"' not in page_header, url


def test_header_css_uses_two_row_grid_shell_and_theme_variables_only(client):
    css = client.get("/static/base.css").text
    header_css = css[css.index(".page-header {"):css.index(".health {")]

    assert "display: grid;" in header_css
    assert 'grid-template-areas: "brand usage utility";' in header_css
    assert '"brand usage usage"' in header_css
    assert '"brand subheader utility"' in header_css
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
