"""The standing Ideas project (Dan, 2026-12-02)."""

import subprocess
from contextlib import closing
from pathlib import Path

from app import ideas, main
from app import core
from app.db import connect, save_texts
from app.projects import ensure_standing, load_types
from app.runs import create_task, start_run, whole_runs
from conftest import link, uid

TYPES = load_types(core.TYPES_DIR)


def _ideas_project(settings) -> int:
    with closing(connect(settings.db_path)) as conn:
        assert ensure_standing(conn, settings.projects_root, TYPES) == []
        return conn.execute("SELECT id FROM projects WHERE type = 'ideas'").fetchone()["id"]


def _say(settings, project_id, title, text, reply, follows=None) -> int:
    """One message of an idea thread, answered."""
    with closing(connect(settings.db_path)) as conn:
        task_id = create_task(conn, project_id, title, text, "docs", "ollama", follows)
        run_id = start_run(conn, task_id, "ollama")
        conn.execute("UPDATE runs SET exit_code = 0, finished_at = started_at "
                     "WHERE id = ?", (run_id,))
        save_texts(conn, run_id, stdout=reply)
        conn.commit()
    return run_id


def test_standing_projects_are_made_once_and_pinned(client, settings):
    project_id = _ideas_project(settings)
    with closing(connect(settings.db_path)) as conn:
        assert ensure_standing(conn, settings.projects_root, TYPES) == []
        rows = conn.execute("SELECT name, pinned FROM projects WHERE type = 'ideas'").fetchall()
    assert [(r["name"], r["pinned"]) for r in rows] == [("Ideas", 1)]
    assert (settings.projects_root / "Ideas" / "project.yaml").is_file()
    assert project_id


def test_an_existing_ideas_folder_is_added_not_replaced(client, settings):
    folder = settings.projects_root / "Ideas"
    folder.mkdir()
    (folder / "old.md").write_text("kept\n", encoding="utf-8")
    _ideas_project(settings)
    assert (folder / "old.md").read_text(encoding="utf-8") == "kept\n"


def test_standing_projects_cannot_be_deleted_or_added(client, settings):
    project_id = _ideas_project(settings)
    response = client.post(f"/projects/{project_id}/delete", data={"delete_folder": "1"})
    assert "standing project" in response.text
    assert (settings.projects_root / "Ideas").is_dir()
    assert "Delete project" not in client.get(f"/settings?tab=project&project={uid(project_id)}").text
    assert ">Ideas</option>" not in client.get("/").text


def test_threads_group_follow_ups_under_their_idea(client, settings):
    project_id = _ideas_project(settings)
    first = _say(settings, project_id, "Fishing game", "cozy", "Nice. Which platform?")
    other = _say(settings, project_id, "Recipe app", "meal plans", "Who is it for?")
    reply = _say(settings, project_id, "Follow-up: Fishing game", "PC", "Then Godot.", first)
    with closing(connect(settings.db_path)) as conn:
        found = ideas.threads(whole_runs(conn, project_id))
    assert [(t["root"], [r["id"] for r in t["runs"]]) for t in found] == [
        (first, [first, reply]), (other, [other])]

    page = client.get(f"/projects/{project_id}").text
    assert "New idea" in page and "Make a plan" not in page
    assert "Then Godot." in page and "Who is it for?" in page


def test_make_this_a_project(client, settings):
    project_id = _ideas_project(settings)
    first = _say(settings, project_id, "Cozy fishing game!", "A cozy fishing game", "Which platform?")
    _say(settings, project_id, "Follow-up: Cozy fishing game!", "PC", "Then Godot.", first)

    form = client.get(f"/projects/{project_id}/ideas/{first}/promote").text
    assert 'value="Cozy fishing game"' in form
    assert 'value="game" selected' in form
    assert "A cozy fishing game</textarea>" in form

    response = client.post(f"/projects/{project_id}/ideas/{first}/promote",
                           data={"name": "Cozy fishing game", "type": "game", "goal": "A cozy fishing game"})
    with closing(connect(settings.db_path)) as conn:
        new_id = conn.execute("SELECT id FROM projects WHERE name = ?", ("Cozy fishing game",)).fetchone()["id"]
    assert response.headers["HX-Redirect"] == f"{link(new_id)}?from_idea=1"
    assert response.headers["HX-Redirect"].endswith("?from_idea=1")

    folder = settings.projects_root / "Cozy fishing game"
    idea_md = (folder / "notes" / "idea.md").read_text(encoding="utf-8")
    assert "Which platform?" in idea_md and "Then Godot." in idea_md
    tracked = subprocess.run(["git", "ls-files", "notes/idea.md"], cwd=folder,
                             capture_output=True, text=True).stdout
    assert tracked.strip() == "notes/idea.md"       # in the first commit

    page = client.get(f"/projects/{new_id}?from_idea=1").text
    assert "The discussion that led here is in notes/idea.md." in page

    ideas_page = client.get(f"/projects/{project_id}").text
    assert f'href="{link(new_id)}">Cozy fishing game</a>' in ideas_page
    assert f"/ideas/{first}/promote" not in ideas_page


def test_promote_shows_errors_in_the_form(client, settings):
    project_id = _ideas_project(settings)
    first = _say(settings, project_id, "Idea", "x", "y")
    response = client.post(f"/projects/{project_id}/ideas/{first}/promote",
                           data={"name": "Ideas", "type": "game", "goal": "x"})
    assert "already exists" in response.text
    response = client.post(f"/projects/{project_id}/ideas/{first}/promote",
                           data={"name": "New", "type": "ideas", "goal": "x"})
    assert "Pick a project type." in response.text


def test_name_and_type_suggestions(tmp_path):
    (tmp_path / "Pong").mkdir()
    assert ideas.suggest_name("Pong!", tmp_path) == "Pong 2"
    assert ideas.suggest_name("???", tmp_path) == "New project"
    assert ideas.guess_type("a website for my bakery", TYPES) == "website"
    assert ideas.guess_type("something vague", TYPES) == "utility"


def test_ask_qwen_never_falls_through_to_a_paid_agent(client, settings):
    project_id = _ideas_project(settings)          # the fixture's health: no ollama, claude_code up
    response = client.post(f"/projects/{project_id}/tasks", headers={"HX-Request": "true"},
                           data={"type": "docs", "title": "Fishing game", "description": "cozy",
                                 "agent": "ollama", "error_slot": "idea-error-new"})
    assert response.headers["HX-Retarget"] == "#idea-error-new"     # the form and its draft stay
    assert response.headers["HX-Reswap"] == "innerHTML"
    assert response.text.startswith("Qwen isn&#x27;t available")
    assert "Give to agent" in response.text
    with closing(connect(settings.db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0


def test_an_odd_error_slot_gets_the_ordinary_form(client, settings):
    project_id = _ideas_project(settings)
    response = client.post(f"/projects/{project_id}/tasks", headers={"HX-Request": "true"},
                           data={"type": "docs", "title": "T", "agent": "ollama", "error_slot": "漢"})
    assert response.status_code == 200
    assert "HX-Retarget" not in response.headers
