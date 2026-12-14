"""Persistent header container, inline usage bar, and optional subheader slot."""

from contextlib import closing
from pathlib import Path

from app import launch, main, planner, plans
from app.db import connect
from tests.conftest import uid


def _split_shell(page: str) -> tuple[str, str, str]:
    """Return (page_header_html, top_row_html, content_html)."""
    header_shell, rest = page.split('<div class="layout">', 1)
    assert '<div class="page-header">' in header_shell
    page_header = header_shell.split('<div class="page-header">', 1)[1]
    top_row = page_header.split('<header class="row">', 1)[1].split("</header>", 1)[0]
    content = rest.split('<div class="content">', 1)[1]
    return page_header, top_row, content


def test_persistent_header_holds_usage_and_disk_banner_above_layout(client, monkeypatch):
    monkeypatch.setattr(main, "_disk_low", lambda: "Low disk space.")
    page = client.get("/").text
    page_header, top_row, content = _split_shell(page)

    logo_pos = top_row.index('class="header-logo"')
    usage_snippet = '<div id="usage" hx-get="/usage" hx-trigger="load" hx-swap="outerHTML"></div>'
    usage_pos = top_row.index(usage_snippet)
    menu_pos = top_row.index('class="button quiet menu-button"')
    settings_pos = top_row.index('class="button quiet settings-link"')
    assert logo_pos < usage_pos < menu_pos < settings_pos

    assert 'id="usage"' not in content
    assert '<p class="disk-low-banner" role="status">Low disk space.' in page_header
    assert 'class="disk-low-banner"' not in content


def test_home_puts_squirrel_bar_in_subheader_and_keeps_htmx_wiring(client):
    page = client.get("/").text
    page_header, _, content = _split_shell(page)

    assert '<div class="subheader">' in page_header
    subheader = page_header.split('<div class="subheader">', 1)[1]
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
    page_header, _, content = _split_shell(page)

    assert '<div class="subheader">' in page_header
    subheader = page_header.split('<div class="subheader">', 1)[1]
    assert '<section class="panel title-bar">' in subheader
    assert "My Game" in subheader
    assert 'class="play-menu"' in subheader
    assert "&#9654; Play" in subheader
    assert "Open &amp; play &lt;web&gt;" in subheader
    assert "&#9874; Build" in subheader
    assert f'/settings?tab=project&amp;project={uid(1)}' in subheader
    expected_path = str(settings.projects_root / "My Game")
    assert f'<p class="muted folder"><code>{expected_path}</code></p>' in subheader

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
        page_header, top_row, content = _split_shell(response.text)
        assert 'id="usage"' in top_row, url
        assert 'id="usage"' not in content, url
        assert 'class="subheader"' not in page_header, url
