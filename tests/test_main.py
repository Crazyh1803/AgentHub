import dataclasses
import json
import re
from contextlib import closing
from datetime import datetime, timezone

import pytest
from conftest import FakeAgent, FakeTool, link, uid

from app import main
from app import phone_view
from app.routes import planning as planning_routes
from app.routes import hub_settings as hub_settings_routes
from app.routes import make as make_routes
from app import engine
from app import core
from app.adapters.base import RunResult
from app.db import connect
from app.settings import read_config


def test_index_serves_page_with_comfy_theme(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "/themes/comfy.css" in response.text


def test_comfy_theme_sets_all_variables(client):
    css = client.get("/themes/comfy.css").text
    for name in ("--bg", "--panel", "--text", "--muted", "--accent",
                 "--font-ui", "--font-mono", "--radius"):
        assert name in css


def test_base_css_and_htmx_are_served(client):
    assert client.get("/static/base.css").status_code == 200
    assert client.get("/static/vendor/htmx.min.js").status_code == 200


def test_every_page_loads_the_copy_button(client):
    assert "/static/copy.js" in client.get("/").text
    script = client.get("/static/copy.js").text
    assert "isConnected" in script          # live output swapped by htmx is not copied stale


def test_index_shows_empty_list_and_form_with_all_types(client):
    page = client.get("/").text
    assert "No projects yet" in page
    for label in ("Game", "Utility app", "3D print"):
        assert f">{label}</option>" in page


def test_new_project_form_creates_and_lists_the_project(client, settings):
    response = client.post("/projects", data={"name": "MyGame", "type": "game", "goal": "Fun"})
    assert response.status_code == 200
    assert "MyGame" in response.text
    assert (settings.projects_root / "MyGame" / "project.yaml").is_file()
    assert "MyGame" in client.get("/").text


def test_project_page_lists_the_assets_indexed_at_creation(client):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    assert f'href="{link(1)}"' in client.get("/").text

    page = client.get("/projects/1").text
    assert "MyGame" in page
    page = client.get("/projects/1/assets").text
    assert "project.yaml" in page
    assert "decisions.md" in page
    assert ".gitkeep" not in page


def test_rescan_picks_up_new_files(client, settings):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    texture = settings.projects_root / "MyGame" / "assets" / "textures" / "wall.png"
    texture.write_bytes(b"12345")
    textures = "/projects/1/assets/folder?path=assets/textures"
    assert "wall.png" not in client.get(textures).text

    assert '<section id="assets"' in client.post("/projects/1/rescan").text
    assert "assets/textures/wall.png" in client.get(textures).text


def test_settings_show_adapter_health_and_the_header_counts_agents_down(client):
    page = client.get("/settings?tab=agents").text
    assert "claude_code: available" in page
    assert "codex: unavailable" in page
    header = client.get("/").text
    assert "1 agent down" in header
    assert "codex: unavailable" not in header           # the list moved to Settings (v0.4 L3)


def test_recheck_runs_the_checks_again(client, monkeypatch):
    from app import main
    from app import phone_view
    from app.routes import planning as planning_routes
    from app.routes import hub_settings as hub_settings_routes
    from app.routes import make as make_routes
    from app import engine
    from app import core

    monkeypatch.setattr(hub_settings_routes, "check_health", lambda adapters, *_: {"claude_code": False, "codex": True})
    monkeypatch.setattr(hub_settings_routes, "check_logins", lambda *_: {})
    section = client.post("/health/recheck").text
    assert "claude_code: unavailable" in section
    assert "codex: available" in section
    assert "codex: available" in client.get("/settings?tab=agents").text


def test_a_logged_out_agent_is_named_on_every_page_until_recheck(client, monkeypatch):
    from app import core
    from app.routes import hub_settings as hub_settings_routes

    monkeypatch.setattr(core, "logged_out", {})       # put back after the test
    note = "Claude is logged out."
    monkeypatch.setattr(hub_settings_routes, "check_health", lambda *_: {"claude_code": False})
    monkeypatch.setattr(hub_settings_routes, "check_logins", lambda *_: {"claude_code": note})
    section = client.post("/health/recheck").text
    assert "claude_code: logged out" in section
    assert 'id="logged-out" hx-swap-oob="true"' in section and note in section
    page = client.get("/").text
    assert note in page and "hx-swap-oob" not in page.split('id="logged-out"')[1][:30]

    monkeypatch.setattr(hub_settings_routes, "check_health", lambda *_: {"claude_code": True})
    monkeypatch.setattr(hub_settings_routes, "check_logins", lambda *_: {})
    section = client.post("/health/recheck").text
    assert 'id="logged-out"' in section and note not in section        # the banner is replaced by nothing
    assert note not in client.get("/").text


def test_unknown_project_is_a_404(client):
    assert client.get("/projects/999").status_code == 404
    assert client.post("/projects/999/rescan").status_code == 404


def test_new_project_form_shows_errors_and_keeps_input(client):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    duplicate = client.post("/projects", data={"name": "MyGame", "type": "game"})
    assert "already exists" in duplicate.text
    assert 'value="MyGame"' in duplicate.text

    unknown = client.post("/projects", data={"name": "Other", "type": "nope"})
    assert "Pick a project type" in unknown.text


def test_project_page_has_the_brief_preview_form(client):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    page = client.get("/projects/1").text
    assert f'hx-post="{link(1)}/brief"' in page
    assert ">codex</option>" in page


def test_brief_preview_shows_the_packed_brief(client):
    client.post("/projects", data={"name": "MyGame", "type": "game", "goal": "Fun"})
    response = client.post(
        "/projects/1/brief",
        data={"title": "Read project.yaml", "description": "Check it.", "agent": "codex"},
    )
    assert response.status_code == 200
    assert "# Task: Read project.yaml" in response.text
    assert "- Goal: Fun" in response.text
    assert "### `project.yaml`" in response.text
    assert "of 24000 characters" in response.text


def test_a_codex_brief_says_not_to_start_a_browser(client, monkeypatch):
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": True})
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    response = client.post("/projects/1/brief",
                           data={"title": "Check it", "description": "Look.", "agent": "codex"})
    text = response.text.replace("&#39;", "'")
    assert "start a browser yourself" in text
    assert "project's own tests" in text and "needs a look in a real browser" in text


def test_a_task_brief_carries_the_project_types_checklist(client):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    response = client.post("/projects/1/brief",
                           data={"title": "Add jumping", "description": "Space jumps.", "agent": "claude_code"})
    assert "## Checklist" in response.text
    assert "- Playable build runs" in response.text      # from types/game.yaml


def test_brief_preview_needs_something_to_do(client):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    response = client.post("/projects/1/brief", data={"title": " ", "agent": "codex"})
    assert "Say what should happen." in response.text
    assert "# Task" not in response.text


def test_without_a_title_the_first_line_is_the_title(client):
    """RV23: one box. A long first line is cut at a word."""
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    response = client.post("/projects/1/brief", data={"title": "", "agent": "codex",
                                                      "description": "\nAdd jumping\nSpace makes the player jump."})
    assert "# Task" in response.text and "Add jumping" in response.text
    from app.engine import _first_line
    long = "word " * 30
    assert _first_line(long).endswith("…") and len(_first_line(long)) <= 81


@pytest.fixture
def fake_agent(monkeypatch):
    """Replace the real CLIs with a stand-in that writes one file."""
    agent = FakeAgent()
    monkeypatch.setattr(core, "adapters", {"claude_code": agent, "codex": agent})
    return agent


def test_preview_says_which_agent_would_get_the_task_and_why(client):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    response = client.post(
        "/projects/1/brief", data={"title": "Add jumping", "type": "code", "agent": "auto"}
    )
    # The game type sends code to codex, which is down in these tests.
    assert "<strong>claude_code</strong>" in response.text
    assert "codex (default for code tasks in the game type) is unavailable" in response.text


def test_sending_a_task_runs_it_and_the_run_page_shows_the_result(client, fake_agent):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    response = client.post(
        "/projects/1/tasks",
        data={"title": "Say hello", "description": "", "type": "docs", "agent": "claude_code"},
    )
    assert response.headers["HX-Redirect"] == "/runs/1"

    # TestClient finishes the background run before it returns.
    page = client.get("/runs/1").text
    assert "Run #1: Say hello" in page
    assert "done" in page
    assert "src/hello.txt" in page
    assert 'hx-get="/runs/1/status"' not in page     # finished: no more polling
    record = client.get("/runs/1/record").text
    assert "+hello" in record
    assert "# Task: Say hello" in record

    project = client.get("/projects/1/runs").text
    assert 'href="/runs/1"' in project
    assert "src/hello.txt" in client.get("/projects/1/assets/folder?path=src").text       # the asset index was rescanned


def test_a_run_in_progress_polls_and_blocks_a_second_task(client, settings, fake_agent):
    from app.runs import create_task, start_run

    client.post("/projects", data={"name": "MyGame", "type": "game"})
    with closing(connect(settings.db_path)) as conn:
        start_run(conn, create_task(conn, 1, "Slow one", "", "code", "auto"), "claude_code")

    status = client.get("/runs/1/status").text
    assert 'hx-get="/runs/1/status"' in status
    assert "running" in status

    response = client.post("/projects/1/tasks", data={"title": "Another", "type": "code"})
    assert "HX-Redirect" not in response.headers
    assert "already has a run in progress" in response.text


def test_no_available_agent_is_an_error_not_a_run(client, monkeypatch, fake_agent):
    monkeypatch.setattr(core, "health", {"claude_code": False, "codex": False})
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    response = client.post("/projects/1/tasks", data={"title": "Anything", "type": "code"})
    assert "No agent is available" in response.text
    assert client.get("/runs/1").status_code == 404


def test_hackers_theme_sets_all_variables(client):
    css = client.get("/themes/hackers.css").text
    for name in ("--bg", "--panel", "--text", "--muted", "--accent",
                 "--font-ui", "--font-mono", "--radius"):
        assert name in css


def test_settings_offer_every_theme(client):
    page = client.get("/settings").text
    assert 'hx-post="/settings/theme"' in page
    assert '<option value="comfy" selected>' in page
    assert '<option value="hackers" >' in page


def test_picking_a_theme_saves_it_and_later_pages_use_it(client):
    assert client.post("/settings/theme", data={"theme": "hackers"}).status_code == 204
    assert "/themes/hackers.css" in client.get("/").text
    assert read_config(hub_settings_routes.SETTINGS_FILE)["default_theme"] == "hackers"
    assert hub_settings_routes.SETTINGS_FILE.read_text(encoding="utf-8") == "default_theme: comfy   # keep me\n"    # RV1


def test_an_unknown_theme_is_refused(client):
    assert client.post("/settings/theme", data={"theme": "../config/x"}).status_code == 400
    assert "/themes/comfy.css" in client.get("/").text


def test_pages_report_opening_and_closing(client, monkeypatch):
    from app.autoclose import Presence

    presence = Presence()
    monkeypatch.setattr(core, "presence", presence)
    assert "/static/autoclose.js" in client.get("/").text
    assert client.post("/window/open").status_code == 204
    assert presence.open_pages == 1
    assert client.post("/window/close").status_code == 204
    assert presence.open_pages == 0


def test_a_run_gets_the_time_limit_set_for_its_agent(client, monkeypatch, tmp_path, fake_agent):
    capabilities = tmp_path / "capabilities.yaml"
    capabilities.write_text("claude_code:\n  run_timeout_minutes: 45\n", encoding="utf-8")
    monkeypatch.setattr(core, "CAPABILITIES_FILE", capabilities)
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    client.post("/projects/1/tasks", data={"title": "Hi", "type": "docs", "agent": "claude_code"})
    assert type(fake_agent).last_timeout_s == 2700
    assert fake_agent.run_timeout_s == 1800     # the shared adapter is left alone


def test_a_timed_out_run_says_so_in_the_log(client, settings, fake_agent):
    from app.runs import create_task, start_run

    client.post("/projects", data={"name": "MyGame", "type": "game"})
    with closing(connect(settings.db_path)) as conn:
        run_id = start_run(conn, create_task(conn, 1, "Big job", "", "code", "auto"), "codex")
        conn.execute(
            "UPDATE runs SET finished_at = started_at, duration_s = 1800, exit_code = 124 WHERE id = ?",
            (run_id,),
        )
        conn.commit()
    assert "timed out (exit code 124)" in client.get(f"/runs/{run_id}").text
    assert "timed out (exit code 124)" in client.get("/projects/1/runs").text


def test_times_are_shown_in_local_time():
    from datetime import datetime, timezone

    stamp = "2026-11-18T15:04:05+00:00"
    expected = datetime(2026, 11, 18, 15, 4, 5, tzinfo=timezone.utc).astimezone()
    assert main.local_time(stamp) == expected.strftime("%Y-%m-%d %H:%M:%S")
    assert main.local_time(None) == ""
    assert main.local_time("not a time") == "not a time"


def test_deleting_a_project_from_its_settings(client, settings):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    assert f'hx-post="{link(1)}/delete"' in client.get(f"/settings?tab=project&project={uid(1)}").text
    response = client.post("/projects/1/delete", data={})
    assert response.headers["HX-Redirect"] == "/"
    assert client.get("/projects/1").status_code == 404
    assert (settings.projects_root / "MyGame").is_dir()        # folder kept

    client.post("/projects", data={"name": "Other", "type": "game"})
    with closing(connect(settings.db_path)) as conn:
        (other_id,) = conn.execute("SELECT id FROM projects WHERE name = 'Other'").fetchone()
    client.post(f"/projects/{other_id}/delete", data={"delete_folder": "1"})
    assert not (settings.projects_root / "Other").exists()


def test_a_busy_project_cannot_be_deleted(client, settings):
    from app.runs import create_task, start_run

    client.post("/projects", data={"name": "MyGame", "type": "game"})
    with closing(connect(settings.db_path)) as conn:
        start_run(conn, create_task(conn, 1, "Slow", "", "code", "auto"), "codex")
    response = client.post("/projects/1/delete", data={"delete_folder": "1"})
    assert "run in progress" in response.text
    assert (settings.projects_root / "MyGame").is_dir()


def test_uploading_files_saves_and_lists_them(client, settings):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    files = [("files", ("logo.png", b"png", "image/png")), ("files", ("spec.md", b"# s", "text/markdown"))]
    section = client.post("/projects/1/upload", data={"folder": "assets/refs"}, files=files).text
    assert "Saved" in section and "assets/refs/logo.png" in section
    assert (settings.projects_root / "MyGame" / "assets" / "refs" / "spec.md").read_bytes() == b"# s"

    again = client.post("/projects/1/upload", data={"folder": "assets/refs"}, files=files[:1]).text
    assert "already exists" in again

    outside = client.post("/projects/1/upload", data={"folder": "../x"}, files=files[:1]).text
    assert "not a folder inside the project" in outside


def test_a_run_uses_the_model_set_for_its_agent(client, monkeypatch, tmp_path, fake_agent):
    capabilities = tmp_path / "capabilities.yaml"
    capabilities.write_text("claude_code:\n  model: sonnet\n", encoding="utf-8")
    monkeypatch.setattr(core, "CAPABILITIES_FILE", capabilities)
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    client.post("/projects/1/tasks", data={"title": "Hi", "type": "docs", "agent": "claude_code"})
    assert type(fake_agent).last_model == "sonnet"
    assert fake_agent.model is None             # the shared adapter is left alone


@pytest.fixture
def model_config(monkeypatch, tmp_path):
    capabilities = tmp_path / "capabilities.yaml"
    capabilities.write_text(
        "claude_code:\n  model: sonnet\n  models: [opus, sonnet]\n"
        "codex:\n  models: [gpt-a]\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(core, "CAPABILITIES_FILE", capabilities)


def test_model_list_follows_the_agent(client, model_config):
    auto = client.get("/models", params={"agent": "auto"}).text
    assert "disabled" in auto
    claude = client.get("/models", params={"agent": "claude_code"}).text
    assert "default (sonnet)" in claude
    assert '<option value="opus"' in claude
    codex = client.get("/models", params={"agent": "codex"}).text
    assert "default (the CLI&#39;s own)" in codex
    assert '<option value="gpt-a"' in codex


def test_a_model_picked_on_the_form_is_used_and_recorded(client, model_config, fake_agent, settings):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    preview = client.post("/projects/1/brief", data={"title": "Hi", "type": "docs", "agent": "claude_code", "model": "opus"})
    assert "<strong>opus</strong>" in preview.text
    client.post("/projects/1/tasks", data={"title": "Hi", "type": "docs", "agent": "claude_code", "model": "opus"})
    assert type(fake_agent).last_model == "opus"
    assert "<dd>opus</dd>" in client.get("/runs/1").text
    report = (settings.projects_root / "MyGame" / "runs" / "1.md").read_text(encoding="utf-8")
    assert "- Model: opus" in report


def test_a_model_not_in_the_list_is_refused(client, model_config, fake_agent):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    response = client.post("/projects/1/tasks", data={"title": "Hi", "type": "docs", "agent": "claude_code", "model": "gpt-a"})
    assert "not in the model list for claude_code" in response.text
    assert client.get("/runs/1").status_code == 404


def test_on_fallback_the_other_agent_uses_its_own_default(client, model_config, fake_agent):
    # codex is down in these tests, so a codex task falls back to claude_code.
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    client.post("/projects/1/tasks", data={"title": "Hi", "type": "code", "agent": "codex", "model": "gpt-a"})
    assert type(fake_agent).last_model == "sonnet"
    assert "<dd>sonnet</dd>" in client.get("/runs/1").text


def test_follow_up_from_a_run_page_carries_the_thread(client, fake_agent, settings):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    client.post("/projects/1/tasks", data={"title": "Say hello", "type": "docs", "agent": "claude_code"})
    assert f'href="{link(1)}?follow=1#task"' in client.get("/runs/1").text

    page = client.get("/projects/1", params={"follow": 1}).text
    assert "Following up on" in page
    assert 'name="follows_run_id" value="1"' in page
    assert 'value="Follow-up: Say hello"' in page

    form = {"title": "Follow-up: Say hello", "description": "Say it louder.", "type": "docs",
            "agent": "claude_code", "follows_run_id": "1"}
    preview = client.post("/projects/1/brief", data=form).text
    assert "## Earlier in this thread" in preview
    assert "### Run 1: Say hello" in preview
    assert "got " in preview                    # run 1's report

    client.post("/projects/1/tasks", data=form)
    run2 = client.get("/runs/2").text
    assert 'href="/runs/1">run #1</a>' in run2
    assert "↳ #1" in client.get("/projects/1/runs").text
    report = (settings.projects_root / "MyGame" / "runs" / "2.md").read_text(encoding="utf-8")
    assert "- Follows: run 1" in report


def test_a_follow_up_of_another_projects_run_is_refused(client, fake_agent):
    client.post("/projects", data={"name": "A", "type": "game"})
    client.post("/projects", data={"name": "B", "type": "game"})
    client.post("/projects/1/tasks", data={"title": "Hi", "type": "docs", "agent": "claude_code"})
    response = client.post("/projects/2/tasks", data={"title": "x", "type": "docs", "follows_run_id": "1"})
    assert "not in this project" in response.text
    assert "Following up on" not in client.get("/projects/2", params={"follow": 1}).text


def test_adding_an_existing_folder_from_the_home_page(client, tmp_path):
    folder = tmp_path / "Old App"
    (folder / "src").mkdir(parents=True)
    (folder / "src" / "app.kt").write_text("fun main() {}\n", encoding="utf-8")
    assert 'hx-post="/projects/import"' in client.get("/").text

    section = client.post("/projects/import", data={"folder": str(folder), "type": "utility"}).text
    assert "Old App" in section
    assert "src/app.kt" in client.get("/projects/1/assets/folder?path=src").text

    again = client.post("/projects/import", data={"folder": str(folder), "type": "utility"}).text
    assert "already the project" in again
    assert f'value="{folder}"' in again


def test_usage_panel_shows_each_agents_reading(client, monkeypatch, tmp_path, settings):
    caps = tmp_path / "caps.yaml"
    caps.write_text(f"codex:\n  usage:\n    reader: codex_logs\n    logs: {tmp_path / 'none'}\n", encoding="utf-8")
    monkeypatch.setattr(core, "CAPABILITIES_FILE", caps)
    monkeypatch.setattr(core, "_usage", {"at": None, "readings": {}})
    assert 'hx-get="/usage"' in client.get("/settings").text       # Home asks for the compact one (RV22)
    panel = client.get("/usage").text
    assert "<strong>codex</strong>" in panel
    assert "no limit known" in panel
    assert (settings.db_path.parent / "usage" / "codex.json").is_file()


def test_short_tokens():
    assert [main.tokens.short(n) for n in (None, 950, 12345, 3171975)] == ["?", "950", "12k", "3.2M"]


def test_usage_panel_carries_gauge_data_and_pages_load_the_gauges(client, monkeypatch, tmp_path):
    import json as _json
    import re

    caps = tmp_path / "caps.yaml"
    caps.write_text(f"codex:\n  usage:\n    reader: codex_logs\n    logs: {tmp_path / 'none'}\n", encoding="utf-8")
    monkeypatch.setattr(core, "CAPABILITIES_FILE", caps)
    monkeypatch.setattr(core, "_usage", {"at": None, "readings": {}})
    page = client.get("/").text
    for name in ("gauges", "dial", "terminal"):
        assert f"/static/gauges/{name}.js?v=" in page
    assert client.get("/static/gauges/dial.js").status_code == 200
    panel = client.get("/usage").text
    data = _json.loads(re.search(r'class="usage-data">(.*?)</script>', panel, re.S).group(1))
    assert data["codex"]["available"] is False          # codex is down in these tests
    assert data["codex"]["near_limit"] is False


def test_every_theme_names_a_gauge_style_that_exists(client):
    for theme in core.themes():
        css = client.get(f"/themes/{theme}.css").text
        style = re.search(r"--gauge-style:\s*([\w-]+)", css).group(1)
        assert (core.WEB_DIR / "gauges" / f"{style}.js").is_file()


def test_preview_passes_over_an_agent_low_on_quota(client, monkeypatch):
    from app.usage import Usage, Window

    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": True})
    monkeypatch.setattr(core, "_usage", {"at": float("inf"), "readings": {
        "codex": Usage(agent="codex", windows=[Window(name="5h", pct_used=0.96)])}})
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    page = client.post("/projects/1/brief", data={"title": "Add jumping", "type": "code", "agent": "auto"}).text
    assert "Would go to <strong>claude_code</strong>" in page
    assert "96% of its 5h quota used" in page


def test_every_page_has_the_projects_sidebar(client):
    assert 'id="sidebar"' in client.get("/").text
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    page = client.get("/projects/1").text
    assert 'class="sidebar-item current' in page
    assert 'aria-current="page"' in page


def test_creating_a_project_tells_the_sidebar_to_refresh(client):
    response = client.post("/projects", data={"name": "MyGame", "type": "game"})
    assert response.headers["HX-Trigger"] == "projects-changed"
    assert ">MyGame</span>" in client.get("/sidebar").text


def test_sidebar_groups_projects_and_keeps_closed_groups_closed(client):
    client.post("/projects", data={"name": "Sammy", "type": "game"})
    client.post("/projects", data={"name": "Rack", "type": "3d-print"})
    sidebar = client.get("/sidebar").text
    assert sidebar.index(">Games</span>") < sidebar.index(">Sammy</span>")         < sidebar.index(">Print &amp; model</span>") < sidebar.index(">Rack</span>")
    assert '<details class="sidebar-group" data-group="games" open>' in sidebar
    client.cookies.set("agenthub_sidebar_closed", "games")
    sidebar = client.get("/sidebar").text
    assert '<details class="sidebar-group" data-group="games">' in sidebar
    assert '<details class="sidebar-group" data-group="print-model" open>' in sidebar


def test_pin_button_moves_the_project_to_the_top(client):
    client.post("/projects", data={"name": "First", "type": "game"})
    client.post("/projects", data={"name": "Second", "type": "game"})
    sidebar = client.post("/projects/1/pin", data={"pinned": "1", "current": "2"}).text
    assert sidebar.index(">First</span>") < sidebar.index(">Second</span>")
    assert 'aria-label="Unpin First"' in sidebar
    assert "?current=2" in sidebar

    sidebar = client.post("/projects/1/pin", data={"pinned": "0"}).text
    assert 'aria-label="Pin First"' in sidebar


def test_pinning_a_missing_project_is_404(client):
    assert client.post("/projects/99/pin", data={"pinned": "1"}).status_code == 404


def test_sidebar_marks_running_and_failed_projects(client, settings):
    client.post("/projects", data={"name": "Busy", "type": "game"})
    client.post("/projects", data={"name": "Broken", "type": "game"})
    with closing(connect(settings.db_path)) as conn:
        for project_id, status in ((1, "running"), (2, "failed")):
            conn.execute(
                "INSERT INTO tasks (project_id, title, type, status, created_at) "
                "VALUES (?, 't', 'code', ?, '2026-01-01T00:00:00+00:00')",
                (project_id, status),
            )
        conn.commit()
    sidebar = client.get("/sidebar").text
    assert 'class="dot running"' in sidebar
    assert 'class="dot failed"' in sidebar


def _add_run(settings, project_id, title, finished):
    with closing(connect(settings.db_path)) as conn:
        task_id = conn.execute(
            "INSERT INTO tasks (project_id, title, type, created_at) "
            "VALUES (?, ?, 'code', '2026-01-01T00:00:00+00:00')",
            (project_id, title),
        ).lastrowid
        conn.execute(
            "INSERT INTO runs (task_id, agent, started_at, finished_at, exit_code) "
            "VALUES (?, 'codex', '2026-01-01T00:00:00+00:00', ?, ?)",
            (task_id, "2026-01-01T00:01:00+00:00" if finished else None, 0 if finished else None),
        )
        conn.commit()


def test_home_lists_recent_runs_from_every_project_newest_first(client, settings):
    client.post("/projects", data={"name": "Alpha", "type": "game"})
    client.post("/projects", data={"name": "Beta", "type": "game"})
    _add_run(settings, 1, "Fix the jump", finished=True)
    _add_run(settings, 2, "Write the docs", finished=True)
    page = client.get("/").text
    assert "Recent runs" in page
    assert page.index("Write the docs") < page.index("Fix the jump")
    assert f'<a href="{link(2)}">Beta</a>' in page
    assert "<th>Folder</th>" not in page     # the old projects table is gone


def test_recent_runs_poll_only_while_a_run_is_going(client, settings):
    client.post("/projects", data={"name": "Alpha", "type": "game"})
    _add_run(settings, 1, "Done one", finished=True)
    assert "every 3s" not in client.get("/runs/recent").text
    _add_run(settings, 1, "Going one", finished=False)
    assert "every 3s" in client.get("/runs/recent").text


def test_home_without_runs_points_to_the_sidebar(client):
    client.post("/projects", data={"name": "Alpha", "type": "game"})
    assert "Pick a project in the sidebar" in client.get("/").text


def test_creating_a_project_links_to_it(client):
    response = client.post("/projects", data={"name": "MyGame", "type": "game"})
    assert f'Added <a href="{link(1)}">MyGame</a>' in response.text


def test_home_shows_only_the_last_ten_runs(client, settings):
    client.post("/projects", data={"name": "Alpha", "type": "game"})
    for number in range(12):
        _add_run(settings, 1, f"Task {number:02}", finished=True)
    page = client.get("/").text
    assert "Task 11" in page and "Task 02" in page
    assert "Task 01" not in page


def test_add_project_forms_are_dialogs_that_reopen_on_error(client):
    page = client.get("/").text
    assert '<dialog id="new-project"' in page and '<dialog id="add-folder"' in page
    assert "openDialog('new-project')" in page
    assert 'href="/#new-project"' in page        # the sidebar's + link
    assert "data-reopen" not in page

    response = client.post("/projects", data={"name": "", "type": "game"})
    assert "data-reopen" in response.text.split('id="add-folder"')[0]


@pytest.fixture
def fake_tool(client, monkeypatch, tmp_path):
    """A hub tool, available and allowed to run with no agent."""
    caps = tmp_path / "capabilities.yaml"
    caps.write_text("faketool:\n  can_drive: [hub]\n  run_timeout_minutes: 2\n", encoding="utf-8")
    monkeypatch.setattr(core, "CAPABILITIES_FILE", caps)
    monkeypatch.setattr(core, "tools", {"faketool": FakeTool()})
    monkeypatch.setattr(core, "tool_health", {"faketool": True})
    client.post("/projects", data={"name": "Bracket", "type": "3d-print"})
    return caps


def test_tools_are_offered_on_the_task_form_and_in_the_header(client, fake_tool):
    page = client.get("/projects/1").text
    assert 'optgroup label="Tools' in page
    assert '<option value="faketool"' in page
    assert "faketool: available" in client.get("/settings?tab=agents").text


def test_tool_preview_shows_the_command_not_a_brief(client, fake_tool):
    response = client.post("/projects/1/brief", data={
        "title": "Render", "description": "width=40", "type": "other", "agent": "faketool",
    })
    assert "<strong>faketool</strong>" in response.text
    assert "No agent tokens are spent" in response.text
    assert "width=40</pre>" in response.text
    assert "# Task" not in response.text


def test_sending_a_task_to_a_tool_records_a_tool_run(client, fake_tool, settings):
    response = client.post("/projects/1/tasks", data={
        "title": "Render", "description": "width=40", "type": "other", "agent": "faketool",
    })
    assert response.headers["HX-Redirect"] == "/runs/1"

    page = client.get("/runs/1").text
    assert "done" in page
    assert "run by the hub, no agent" in page
    assert "width=40</code>" in page          # the command
    assert "out/params.txt" in page           # files made
    assert "Model" not in page
    with closing(connect(settings.db_path)) as conn:
        run = conn.execute("SELECT agent, model, command, tokens_in FROM runs").fetchone()
    assert (run["agent"], run["model"], run["tokens_in"]) == ("faketool", None, None)
    log = next((settings.projects_root).glob("*/runs/1.md")).read_text(encoding="utf-8")
    assert "- Tool: faketool" in log
    assert "- Parameters: `runs/1-brief.md`" in log


def test_bad_tool_parameters_are_refused_before_a_run(client, fake_tool):
    response = client.post("/projects/1/tasks", data={
        "title": "Render", "description": "forty wide", "type": "other", "agent": "faketool",
    })
    assert "Line 1 is not name=value" in response.text
    assert client.get("/runs/1").status_code == 404


def test_a_tool_not_allowed_for_the_hub_or_missing_never_falls_back(client, fake_tool, monkeypatch, fake_agent):
    fake_tool.write_text("faketool:\n  can_drive: [claude_code]\n", encoding="utf-8")
    data = {"title": "Render", "description": "", "type": "other", "agent": "faketool"}
    assert "add hub to its can_drive" in client.post("/projects/1/tasks", data=data).text

    fake_tool.write_text("faketool:\n  can_drive: [hub]\n", encoding="utf-8")
    monkeypatch.setattr(core, "tool_health", {"faketool": False})
    assert "Faketool is unavailable" in client.post("/projects/1/tasks", data=data).text
    assert client.get("/runs/1").status_code == 404


def test_agent_tools_are_off_until_turned_on(client, fake_agent, settings):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    folder = settings.projects_root / "MyGame"
    assert "<strong>Off.</strong>" in client.get(f"/settings?tab=project&project={uid(1)}").text
    client.post("/projects/1/tasks", data={"title": "Hi", "type": "docs", "agent": "claude_code"})
    assert type(fake_agent).last_run_args == []
    assert not (folder / ".mcp.json").exists()


def test_turning_agent_tools_on_gives_agent_runs_the_hub_server(client, fake_agent, settings):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    folder = settings.projects_root / "MyGame"

    panel = client.post("/projects/1/agent-tools", data={"on": "1"}).text

    assert "<strong>On.</strong>" in panel
    assert "agent-hub" in json.loads((folder / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    client.post("/projects/1/tasks", data={"title": "Hi", "type": "docs", "agent": "claude_code"})
    args = type(fake_agent).last_run_args
    assert args[args.index("--allowedTools") + 1] == "mcp__agent-hub"
    assert fake_agent.run_args == []            # the shared adapter is left alone

    client.post("/projects/1/agent-tools", data={"on": "0"})
    assert not (folder / ".mcp.json").exists()


def test_a_projects_access_entry_reaches_its_agent_runs(client, fake_agent, settings, tmp_path, monkeypatch):
    from app import access
    songs = tmp_path / "songs"
    songs.mkdir()
    config = tmp_path / "access.yaml"
    config.write_text(f"projects:\n  MyGame:\n    folders: ['{songs.as_posix()}']\n"
                      "    commands: [ffmpeg]\n", encoding="utf-8")
    monkeypatch.setattr(access, "CONFIG_FILE", config)
    client.post("/projects", data={"name": "MyGame", "type": "game"})

    client.post("/projects/1/tasks", data={"title": "Hi", "type": "docs", "agent": "claude_code"})

    args = type(fake_agent).last_run_args
    assert args[args.index("--add-dir") + 1] == songs.as_posix()
    assert "Bash(ffmpeg:*)" in args
    assert fake_agent.run_args == []            # the shared adapter is left alone


def test_a_3d_print_project_shows_the_printer_panel(client, monkeypatch):
    from app.tools.printer import Printer
    monkeypatch.setattr(core, "tools", {"printer": Printer()})      # no address set
    client.post("/projects", data={"name": "Bracket", "type": "3d-print"})
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    assert 'id="printer"' in client.get("/projects/1").text
    assert "set `url`" in client.get("/projects/1/printer").text
    assert 'id="printer"' not in client.get("/projects/2").text
    assert client.get("/projects/2/printer").status_code == 404


# --- the Settings page (v0.4 L3) -------------------------------------------------

def test_settings_tabs_and_this_project_only_from_a_project(client):
    page = client.get("/settings").text
    for label in ("General", "Agents and tools"):
        assert f">{label}</a>" in page
    assert "This project" not in page
    assert "This project" not in client.get("/settings?tab=project&project=99").text
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    page = client.get(f"/settings?tab=project&project={uid(1)}").text
    assert ">This project</a>" in page
    assert "Agent tools" in page and "Delete project" in page
    assert f'hx-post="{link(1)}/agent-tools"' in page and f'hx-post="{link(1)}/delete"' in page
    assert f'href="/settings?project={uid(1)}"' in client.get("/projects/1").text     # the header's gear


def test_the_project_page_leaves_agent_tools_and_delete_to_settings(client):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    page = client.get("/projects/1").text
    assert 'id="agent-tools"' not in page and 'id="delete"' not in page
    assert f'href="/settings?tab=project&amp;project={uid(1)}"' in page


def test_close_with_browser_is_saved_for_the_next_start(client):
    response = client.post("/settings/close-with-browser", data={"on": "0"})
    assert "takes effect when the hub starts again" in response.text
    assert read_config(hub_settings_routes.SETTINGS_FILE)["close_with_browser"] is False
    client.post("/settings/close-with-browser", data={"on": "1"})
    assert read_config(hub_settings_routes.SETTINGS_FILE)["close_with_browser"] is True


# --- the project page (v0.4 L4) ----------------------------------------------------

def test_ask_for_work_starts_on_a_single_task_and_the_tabs_count_their_items(client):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    page = client.get("/projects/1").text
    assert 'data-tab="task" aria-selected="true"' in page       # RV23: Single task first
    assert '<div data-panel="plan" hidden>' in page
    assert f'hx-post="{link(1)}/plans"' in page and f'hx-post="{link(1)}/brief"' in page
    for tab in ("plans", "runs", "assets"):
        assert f'data-tab="{tab}"' in page
    assert 'data-remember="agenthub.projectTab"' in page
    assert "No plans yet." in page
    assert "<dt>Folder</dt>" not in page                    # the title bar is one line now


def test_a_follow_up_opens_on_the_task(client, fake_agent):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    client.post("/projects/1/tasks", data={"title": "Hi", "type": "docs", "agent": "claude_code"})
    page = client.get("/projects/1?follow=1").text
    assert 'data-tab="task" aria-selected="true"' in page
    assert '<div data-panel="plan" hidden>' in page
    assert ">Follow-up task</button>" in page


def test_a_plan_error_comes_back_in_the_plan_form(client):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    response = client.post("/projects/1/plans", data={"description": " "})
    assert 'id="plan-form"' in response.text
    assert "Describe what to build first." in response.text


class RewritingQwen(FakeAgent):
    """Qwen answering a parameter rewrite; records the brief it got."""

    name = "ollama"

    def run(self, brief, workdir):
        type(self).last_brief = brief
        now = datetime.now(timezone.utc)
        return RunResult(agent=self.name, started_at=now, finished_at=now, duration_s=1, exit_code=0,
                         stdout="width=60\n", stderr="")


def test_a_tool_follow_up_in_plain_words_is_rewritten_by_qwen(client, fake_tool, monkeypatch, settings):
    monkeypatch.setattr(core, "adapters", {**core.adapters, "ollama": RewritingQwen()})
    monkeypatch.setattr(core, "health", {**core.health, "ollama": True})
    client.post("/projects/1/tasks", data={
        "title": "Render", "description": "width=40\nheight=10", "type": "other", "agent": "faketool"})
    page = client.get("/projects/1?follow=1").text
    assert "The last run's parameters" in page and "width=40\nheight=10</pre>" in page

    data = {"title": "Follow-up: Render", "description": "make it wider", "type": "other",
            "agent": "faketool", "follows_run_id": "1"}
    offer = client.post("/projects/1/brief", data=data).text
    assert "Rewrite with Qwen" in offer and "isn&#39;t name=value lines" in offer

    rewritten = client.post("/projects/1/tool-params", data=data).text
    assert "# asked: make it wider\nwidth=60\nheight=10</textarea>" in rewritten
    assert "height=10 width=60</pre>" in rewritten            # its preview: the command it would run
    assert "## The parameters the last run used\nwidth=40\nheight=10" in RewritingQwen.last_brief
    assert "## The tool's help" in RewritingQwen.last_brief
    assert client.get("/runs/2").status_code == 404          # nothing sent


def test_without_qwen_plain_words_still_get_the_name_value_error(client, fake_tool, monkeypatch):
    monkeypatch.setattr(core, "health", {**core.health, "ollama": False})
    response = client.post("/projects/1/brief", data={
        "title": "Render", "description": "forty wide", "type": "other", "agent": "faketool"})
    assert "Line 1 is not name=value" in response.text and "Rewrite with Qwen" not in response.text
    assert "Ollama is not running" in client.post("/projects/1/tool-params", data={
        "title": "Render", "description": "forty wide", "type": "other", "agent": "faketool"}).text


class SpentAgent(FakeAgent):
    """A CLI that answers with its usage-limit message."""

    def run(self, brief, workdir):
        result = super().run(brief, workdir)
        return dataclasses.replace(result, exit_code=1, stdout="You've hit your 5-hour limit · resets 2:40pm")


def test_a_run_that_hit_the_usage_limit_offers_another_agent(client, monkeypatch):
    monkeypatch.setattr(core, "adapters", {"claude_code": SpentAgent(), "codex": FakeAgent()})
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": True})
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    client.post("/projects/1/tasks", data={"title": "Add jumping", "description": "Space jumps.",
                                           "type": "code", "agent": "claude_code"})
    page = client.get("/runs/1").text
    assert "claude_code hit its usage limit" in page
    assert 'name="agent" value="codex">Retry with codex' in page
    assert "Retry with claude_code" not in page     # it is resting

    # The follow-up form leaves the resting agent to the router.
    follow = client.get("/projects/1", params={"follow": 1}).text
    assert "claude_code is resting" in follow

    client.post("/projects/1/tasks", data={"title": "Add jumping", "description": "Space jumps.",
                                           "type": "code", "agent": "codex", "follows_run_id": ""})
    assert client.get("/runs/2").text.count("hit its usage limit") == 0
    page = client.get("/runs/1").text
    assert 'sent again as <a href="/runs/2">run #2</a> (codex)' in page
    assert "Retry with codex" not in page


def test_a_failed_run_without_a_usage_limit_offers_no_retry(client, monkeypatch):
    monkeypatch.setattr(core, "adapters", {"claude_code": FakeAgent(exit_code=1), "codex": FakeAgent()})
    monkeypatch.setattr(core, "health", {"claude_code": True, "codex": True})
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    client.post("/projects/1/tasks", data={"title": "Hi", "type": "docs", "agent": "claude_code"})
    assert "Retry with" not in client.get("/runs/1").text


@pytest.fixture
def recipe_tool(client, monkeypatch, tmp_path):
    """A recipe (`writer`) in a 3d-print project, whose type doesn't list it yet."""
    import sys
    from app.tools.recipe import Recipe
    writer = Recipe("writer", {
        "executable": sys.executable, "args": ["-c", "print('made')"], "params": {},
        "run_timeout_minutes": 2,
    })
    caps = tmp_path / "capabilities.yaml"
    caps.write_text("{}\n", encoding="utf-8")
    (tmp_path / "recipes.yaml").write_text(
        "writer:\n  executable: python\n  args: []\n  can_drive: [hub]\n  run_timeout_minutes: 2\n",
        encoding="utf-8")
    monkeypatch.setattr(core, "CAPABILITIES_FILE", caps)
    monkeypatch.setattr(core, "tools", {"writer": writer})
    monkeypatch.setattr(core, "tool_health", {"writer": True})
    types = tmp_path / "types"
    types.mkdir()
    for path in core.TYPES_DIR.glob("*.yaml"):
        (types / path.name).write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(core, "TYPES_DIR", types)
    client.post("/projects", data={"name": "Bracket", "type": "3d-print"})
    return types / "3d-print.yaml"


def test_a_recipe_the_type_doesnt_list_is_not_offered_or_run(client, recipe_tool):
    assert '<option value="writer"' not in client.get("/projects/1").text
    response = client.post("/projects/1/tasks", data={
        "title": "Make", "description": "", "type": "other", "agent": "writer"})
    assert "a recipe this project&#39;s type doesn&#39;t list" in response.text
    assert client.get("/runs/1").status_code == 404


def test_a_listed_recipe_runs_with_its_own_time_limit(client, recipe_tool, monkeypatch):
    recipe_tool.write_text(recipe_tool.read_text(encoding="utf-8").replace("tools: [", "tools: [writer, "),
                           encoding="utf-8")
    assert '<option value="writer"' in client.get("/projects/1").text
    seen = {}
    monkeypatch.setattr(engine, "_run_and_rescan",
                        lambda run_id, project_id, runner, *rest: seen.update(timeout=runner.run_timeout_s))
    response = client.post("/projects/1/tasks", data={
        "title": "Make", "description": "", "type": "other", "agent": "writer"})
    assert response.headers["HX-Redirect"] == "/runs/1"
    assert seen["timeout"] == 120


def test_a_recipe_the_type_doesnt_list_never_runs_in_its_pipeline(client, recipe_tool):
    text = recipe_tool.read_text(encoding="utf-8")
    recipe_tool.write_text(text.replace("pipeline:", "pipeline:\n  - writer: a recipe step"), encoding="utf-8")
    page = client.get("/projects/1").text
    assert "writer" in page and "not set up to be run by the hub" in page
    response = client.post("/projects/1/pipeline", data={"title": "Go"})
    assert "Can&#39;t run the pipeline" in response.text
    assert client.get("/runs/1").status_code == 404


def test_the_agent_tools_panel_shows_only_what_mcp_offers(client, recipe_tool, monkeypatch):
    (recipe_tool.parent.parent / "recipes.yaml").write_text(
        "writer:\n  executable: python\n  args: []\n  can_drive: [hub, claude_code]\n", encoding="utf-8")
    assert "writer" not in str(make_routes._agent_tools_context(_project(1))["agent_tools"])
    recipe_tool.write_text(recipe_tool.read_text(encoding="utf-8").replace("tools: [", "tools: [writer, "),
                           encoding="utf-8")
    assert "writer" in make_routes._agent_tools_context(_project(1))["agent_tools"]["claude_code"]
    monkeypatch.setattr(core.tools["writer"], "hub_only", True)
    assert "writer" not in str(make_routes._agent_tools_context(_project(1))["agent_tools"])


def test_a_plan_step_whose_tool_is_gone_fails_instead_of_going_to_an_agent(client, recipe_tool):
    from app import plans
    step = {"worker": "gone_recipe", "input": "", "title": "Make it"}
    with pytest.raises(plans.StepError, match="not a hub tool any more"):
        planning_routes._prepare_step(_project(1), step, {"quality": None, "steps": [step]})
    step["worker"] = "writer"                      # exists, but the type doesn't list it
    with pytest.raises(plans.StepError):
        planning_routes._prepare_step(_project(1), step, {"quality": None, "steps": [step]})


def _project(project_id: int):
    with closing(connect(core.settings.db_path)) as conn:
        return conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()


@pytest.fixture
def nudge_rules(monkeypatch):
    from app.planner import PlannerConfig, Rule
    config = PlannerConfig()
    config.rules = {"3d-print": [Rule("faketool", ("render",)), Rule("agent", ("code",))]}
    monkeypatch.setattr(phone_view.planner, "load_config", lambda: config)


def _preview(agent="auto", title="Render the bracket"):
    return {"title": title, "description": "", "type": "other", "agent": agent}


def test_auto_shows_a_tool_hint_when_the_words_match(client, fake_tool, nudge_rules):
    page = client.post("/projects/1/brief", data=_preview()).text
    assert '"render" looks like a <strong>faketool</strong> job' in page
    assert 'data-nudge-tool="faketool"' in page


@pytest.mark.parametrize("data", [
    _preview(agent="claude_code"),           # an agent picked by hand: never
    _preview(agent="faketool"),
    _preview(title="Write the save code"),   # the rule says agent
    _preview(title="Rendering notes"),       # whole words only
])
def test_no_tool_hint_otherwise(client, fake_tool, nudge_rules, data):
    assert "data-nudge-tool" not in client.post("/projects/1/brief", data=data).text


def test_no_tool_hint_for_a_tool_that_is_down(client, fake_tool, nudge_rules, monkeypatch):
    monkeypatch.setattr(core, "tool_health", {"faketool": False})
    assert "data-nudge-tool" not in client.post("/projects/1/brief", data=_preview()).text


def test_a_description_alone_can_bring_the_hint(client, fake_tool, nudge_rules):
    data = _preview(title="The bracket") | {"description": "Render it at 40 mm"}
    assert 'data-nudge-tool="faketool"' in client.post("/projects/1/brief", data=data).text


def test_no_tool_hint_for_a_tool_the_hub_may_not_run(client, fake_tool, nudge_rules):
    fake_tool.write_text("faketool:\n  can_drive: [claude_code]\n", encoding="utf-8")
    assert "data-nudge-tool" not in client.post("/projects/1/brief", data=_preview()).text


def test_no_tool_hint_for_a_recipe_the_type_doesnt_list(client, recipe_tool, monkeypatch):
    from app.planner import PlannerConfig, Rule
    config = PlannerConfig()
    config.rules = {"3d-print": [Rule("writer", ("write",))]}
    monkeypatch.setattr(phone_view.planner, "load_config", lambda: config)
    data = _preview(title="Write the notes")
    assert "data-nudge-tool" not in client.post("/projects/1/brief", data=data).text
    recipe_tool.write_text(recipe_tool.read_text(encoding="utf-8").replace("tools: [", "tools: [writer, "),
                           encoding="utf-8")
    assert 'data-nudge-tool="writer"' in client.post("/projects/1/brief", data=data).text


def test_a_model_picked_on_the_form_is_checked_when_the_default_is_missing(monkeypatch):
    class Local:
        health_checks_model = True
        model = None

        def available(self):
            return self.model == "installed:1"

    monkeypatch.setattr(core, "adapters", {"ollama": Local()})
    monkeypatch.setattr(core, "health", {"ollama": False})   # its default model is missing
    assert engine._task_health({"agent": "ollama", "model": "installed:1"}) == {"ollama": True}
    assert engine._task_health({"agent": "ollama", "model": "missing:1"}) == {"ollama": False}
    assert engine._task_health({"agent": "ollama", "model": ""}) == {"ollama": False}
    assert engine._task_health({"agent": "auto", "model": ""}) == {"ollama": False}


def test_a_missing_model_picked_on_the_form_is_caught_when_the_default_is_fine(monkeypatch):
    class Local:
        health_checks_model = True
        model = None

        def available(self):
            return self.model == "installed:1"

    monkeypatch.setattr(core, "adapters", {"ollama": Local()})
    monkeypatch.setattr(core, "health", {"ollama": True})    # its default model is installed
    assert engine._task_health({"agent": "ollama", "model": "missing:1"}) == {"ollama": False}


def test_a_runs_tokens_reach_the_pages_and_its_report(client, fake_agent, settings, monkeypatch):
    spent = [(94379, 162, 70619), (None, None, None)]
    real = type(fake_agent).run

    def run(self, brief, workdir):
        done = real(self, brief, workdir)
        done.tokens_in, done.tokens_out, done.tokens_cached = spent.pop(0)
        return done

    monkeypatch.setattr(type(fake_agent), "run", run)
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    for title in ("First", "Second"):
        client.post("/projects/1/tasks", data={"title": title, "type": "docs", "agent": "claude_code"})

    said = "94k in (71k of it cached), 162 out"
    assert f"<dt>Tokens</dt><dd>{said}</dd>" in client.get("/runs/1").text
    assert "<dt>Tokens</dt><dd>unknown (" in client.get("/runs/2").text
    recent = client.get("/runs/recent").text
    assert "94k / 162" in recent and ">unknown</td>" in recent
    reports = "".join(p.read_text(encoding="utf-8") for p in (settings.projects_root / "MyGame" / "runs").glob("*.md"))
    assert f"- Tokens: {said}" in reports and "- Tokens: unknown (" in reports
