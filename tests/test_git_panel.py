import subprocess
import threading

import pytest
from conftest import FakeAgent, link

from app import main
from app.routes import project_pages as project_pages_routes
from app import engine
from app import core

HTMX = {"HX-Request": "true"}


def git(folder, *args):
    return subprocess.run(["git", *args], cwd=folder, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def fake_agent(monkeypatch):
    monkeypatch.setattr(core, "adapters", {"claude_code": FakeAgent(), "codex": FakeAgent()})


def make_project(client, settings):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    return settings.projects_root / "MyGame"


def test_project_page_has_a_git_tab(client, settings):
    make_project(client, settings)
    page = client.get("/projects/1")
    assert 'data-tab="git"' in page.text
    assert f'hx-get="{link(1)}/git"' in page.text


def test_panel_shows_the_branch(client, settings):
    folder = make_project(client, settings)
    branch = git(folder, "branch", "--show-current")
    panel = client.get("/projects/1/git")
    assert panel.status_code == 200
    assert f"<code>{branch}</code>" in panel.text
    assert "nothing uncommitted" in panel.text


def test_create_switch_and_delete_a_branch(client, settings):
    folder = make_project(client, settings)
    first = git(folder, "branch", "--show-current")
    response = client.post(headers=HTMX, url="/projects/1/git/branch", data={"name": "feature/menu"})
    assert "Created and switched to feature/menu" in response.text
    assert git(folder, "branch", "--show-current") == "feature/menu"

    response = client.post(headers=HTMX, url="/projects/1/git/switch", data={"name": first})
    assert git(folder, "branch", "--show-current") == first

    response = client.post(headers=HTMX, url="/projects/1/git/delete", data={"name": "feature/menu"})
    assert "Deleted feature/menu" in response.text
    assert "feature/menu" not in git(folder, "branch")


def test_a_refusal_is_shown_in_the_panel(client, settings):
    make_project(client, settings)
    response = client.post(headers=HTMX, url="/projects/1/git/branch", data={"name": "bad name"})
    assert 'class="error"' in response.text and "not a valid branch name" in response.text


def test_busy_project_keeps_its_branch(client, settings, monkeypatch):
    folder = make_project(client, settings)
    monkeypatch.setattr(core, "busy", lambda conn, project_id: True)
    response = client.post(headers=HTMX, url="/projects/1/git/branch", data={"name": "feature/x"})
    assert "in progress" in response.text
    assert "feature/x" not in git(folder, "branch")
    assert "disabled" in client.get("/projects/1/git").text


def test_a_branch_merged_into_the_checked_out_one_can_be_deleted(client, settings):
    folder = make_project(client, settings)
    client.post(headers=HTMX, url="/projects/1/git/branch", data={"name": "small"})
    (folder / "x.txt").write_text("x", encoding="utf-8")
    git(folder, "add", "-A")
    git(folder, "commit", "-m", "x")          # on small only, not on the default branch
    client.post(headers=HTMX, url="/projects/1/git/branch", data={"name": "big"})
    panel = client.get("/projects/1/git").text
    row = panel.split("<code>small</code>")[1].split("</tr>")[0]
    delete_button = row.split("git/delete")[0].rsplit("<button", 1)[1]
    assert "disabled" not in delete_button
    response = client.post(headers=HTMX, url="/projects/1/git/delete", data={"name": "small"})
    assert "Deleted small" in response.text


def test_a_cross_site_form_cannot_act(client, settings):
    folder = make_project(client, settings)
    response = client.post("/projects/1/git/branch", data={"name": "evil"})
    assert response.status_code == 403
    assert "evil" not in git(folder, "branch")


def test_a_task_is_refused_while_a_git_action_holds_the_branch(client, settings, monkeypatch, fake_agent):
    """GH1 review: the busy check and the git claim are one step, so a run
    can't start while the branch may be moving and commit to the wrong one."""
    make_project(client, settings)
    inside, release = threading.Event(), threading.Event()

    def slow_create(folder, name):
        inside.set()
        release.wait(5)
    monkeypatch.setattr(project_pages_routes.gitops, "create_branch", slow_create)

    git_thread = threading.Thread(
        target=lambda: client.post(headers=HTMX, url="/projects/1/git/branch", data={"name": "x"}))
    git_thread.start()
    try:
        assert inside.wait(5)
        response = client.post("/projects/1/tasks", data={"title": "T", "type": "code"})
        assert "HX-Redirect" not in response.headers
        assert "already has a run in progress" in response.text
        assert not core.admission.locked()   # never held through the git command
    finally:
        release.set()
        git_thread.join(5)
    response = client.post("/projects/1/tasks", data={"title": "T", "type": "code"})
    assert "HX-Redirect" in response.headers


def test_save_and_switch_sends_the_confirmed_branch(client, settings):
    folder = make_project(client, settings)
    first = git(folder, "branch", "--show-current")
    client.post(headers=HTMX, url="/projects/1/git/branch", data={"name": "other"})
    client.post(headers=HTMX, url="/projects/1/git/switch", data={"name": first})
    (folder / "notes" / "n.md").write_text("n", encoding="utf-8")
    panel = client.get("/projects/1/git").text
    assert f'"from": "{first}"' in panel
    response = client.post(headers=HTMX, url="/projects/1/git/switch",
                           data={"name": "other", "save": "1", "from": "someone-else"})
    assert "nothing was saved" in response.text
    response = client.post(headers=HTMX, url="/projects/1/git/switch",
                           data={"name": "other", "save": "1", "from": first})
    assert "Switched to other" in response.text


def test_a_project_removed_before_admission_is_a_404_not_a_broken_run(client, settings, monkeypatch, fake_agent):
    """GH1 review: removal can finish between a request reading the project
    and its admission; the run start re-reads it under the lock."""
    from contextlib import closing
    from app.db import connect
    make_project(client, settings)
    planned = engine._plan_task

    def plan_then_removed(conn, project, form):
        result = planned(conn, project, form)
        with closing(connect(settings.db_path)) as other:
            other.execute("DELETE FROM projects WHERE id = 1")
            other.commit()
        return result
    monkeypatch.setattr(engine, "_plan_task", plan_then_removed)
    response = client.post("/projects/1/tasks", data={"title": "T", "type": "code"})
    assert response.status_code == 404


def test_a_new_project_reusing_the_id_does_not_get_the_run(client, settings, monkeypatch, fake_agent):
    """GH1 review: SQLite can give a removed project's id to a new one; the
    run start checks it is still the same project, not just the same id."""
    from contextlib import closing
    from app.db import connect
    make_project(client, settings)
    planned = engine._plan_task

    def plan_then_replaced(conn, project, form):
        result = planned(conn, project, form)
        with closing(connect(settings.db_path)) as other:
            other.execute("DELETE FROM projects WHERE id = 1")
            other.execute("INSERT INTO projects (id, name, type, path, created_at) "
                          "VALUES (1, 'Other', 'game', ?, '2026-12-04T00:00:00+00:00')",
                          (str(settings.projects_root / "Other"),))
            other.commit()
        return result
    monkeypatch.setattr(engine, "_plan_task", plan_then_replaced)
    response = client.post("/projects/1/tasks", data={"title": "T", "type": "code"})
    assert response.status_code == 404
    with closing(connect(settings.db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0


def test_a_removal_never_takes_a_new_project_that_reused_the_id(client, settings, monkeypatch):
    """GH1 review: the removal checks, under the lock, that the project is
    still the one it read before claiming it; else the confirm would remove
    the new project's folder."""
    from contextlib import closing
    from app.db import connect
    make_project(client, settings)
    replacement = settings.projects_root / "Other"
    replacement.mkdir()
    real_is_standing = project_pages_routes.is_standing

    def replaced_meanwhile(project_type):
        with closing(connect(settings.db_path)) as other:
            other.execute("DELETE FROM projects WHERE id = 1")
            other.execute("INSERT INTO projects (id, name, type, path, created_at) "
                          "VALUES (1, 'Other', 'game', ?, '2026-12-04T00:00:00+00:00')",
                          (str(replacement),))
            other.commit()
        return real_is_standing(project_type)
    monkeypatch.setattr(project_pages_routes, "is_standing", replaced_meanwhile)
    response = client.post("/projects/1/delete", data={"delete_folder": "1"})
    assert response.status_code == 404
    assert replacement.is_dir()


def test_the_same_folder_reimported_in_the_same_second_is_a_new_project(client, settings, monkeypatch, fake_agent):
    """Same id, same path, same created_at: only the uid tells them apart."""
    from contextlib import closing
    from app.db import connect
    make_project(client, settings)
    planned = engine._plan_task

    def plan_then_reimported(conn, project, form):
        result = planned(conn, project, form)
        with closing(connect(settings.db_path)) as other:
            row = other.execute("SELECT * FROM projects WHERE id = 1").fetchone()
            other.execute("DELETE FROM projects WHERE id = 1")
            other.execute("INSERT INTO projects (id, name, type, path, created_at) VALUES (1, ?, ?, ?, ?)",
                          (row["name"], row["type"], row["path"], row["created_at"]))
            other.commit()
        return result
    monkeypatch.setattr(engine, "_plan_task", plan_then_reimported)
    response = client.post("/projects/1/tasks", data={"title": "T", "type": "code"})
    assert response.status_code == 404


# --- GH2 ---------------------------------------------------------------------

def test_merge_button_merges_and_a_conflict_lists_its_files(client, settings):
    folder = make_project(client, settings)
    main_branch = git(folder, "branch", "--show-current")
    client.post(headers=HTMX, url="/projects/1/git/branch", data={"name": "feature"})
    (folder / "notes" / "f.md").write_text("feature", encoding="utf-8")
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", "feature work")
    panel = client.get("/projects/1/git").text
    assert f"Merge into {main_branch}" in panel
    response = client.post(headers=HTMX, url="/projects/1/git/merge", data={"name": "feature"})
    assert "Merged feature" in response.text
    assert git(folder, "branch", "--show-current") == main_branch
    assert f"Merge into {main_branch}</button>" not in response.text       # nothing left to merge

    client.post(headers=HTMX, url="/projects/1/git/branch", data={"name": "clash"})
    (folder / "notes" / "f.md").write_text("clash side", encoding="utf-8")
    git(folder, "commit", "-qam", "clash")
    git(folder, "switch", "-q", main_branch)
    (folder / "notes" / "f.md").write_text("main side", encoding="utf-8")
    git(folder, "commit", "-qam", "main")
    response = client.post(headers=HTMX, url="/projects/1/git/merge", data={"name": "clash"})
    assert "hit conflicts" in response.text and "<code>notes/f.md</code>" in response.text
    assert git(folder, "status", "--porcelain") == ""


def test_merge_is_htmx_only(client, settings):
    make_project(client, settings)
    assert client.post("/projects/1/git/merge", data={"name": "x"}).status_code == 403


# --- GH3: GitHub ----------------------------------------------------------------

def test_panel_offers_create_and_link_when_not_linked(client, settings):
    make_project(client, settings)
    panel = client.get("/projects/1/git")
    assert "Not linked to GitHub" in panel.text
    assert f'hx-post="{link(1)}/git/github/create"' in panel.text
    assert 'value="MyGame"' in panel.text
    assert 'name="public"' in panel.text and "checked" not in panel.text.split('name="public"')[1][:40]


def test_push_and_pull_through_the_panel(client, settings, tmp_path):
    folder = make_project(client, settings)
    bare = tmp_path / "hub.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    git(folder, "remote", "add", "origin", str(bare))
    branch = git(folder, "branch", "--show-current")
    response = client.post("/projects/1/git/push", headers=HTMX)
    assert f"Pushed {branch} to GitHub." in response.text
    assert git(bare, "rev-parse", branch) == git(folder, "rev-parse", "HEAD")
    assert "in step with GitHub" in response.text
    response = client.post("/projects/1/git/pull", headers=HTMX)
    assert "up to date with GitHub" in response.text


def test_github_actions_are_htmx_only(client, settings):
    make_project(client, settings)
    for path in ("push", "pull", "merge-remote", "github/create", "github/link"):
        assert client.post(f"/projects/1/git/{path}").status_code == 403


def test_a_bad_link_url_is_shown(client, settings):
    make_project(client, settings)
    response = client.post("/projects/1/git/github/link", headers=HTMX, data={"url": "C:/repos/x"})
    assert 'class="error"' in response.text and "https or ssh URL" in response.text


def test_settings_shows_the_github_cli(client, monkeypatch):
    from app import github
    monkeypatch.setattr(github, "cli_status",
                        lambda: {"found": True, "signed_in": False, "account": None, "detail": ""})
    page = client.get("/settings/github")
    assert "gh auth login" in page.text
    assert 'hx-get="/settings/github"' in client.get("/settings?tab=agents").text


def test_pull_is_offered_before_the_first_fetch(client, settings, tmp_path):
    folder = make_project(client, settings)
    bare = tmp_path / "hub.git"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    git(folder, "remote", "add", "origin", str(bare))
    panel = client.get("/projects/1/git").text
    pull = panel.split(f'hx-post="{link(1)}/git/pull"')[0].rsplit("<button", 1)[1]
    assert "disabled" not in pull


def test_slow_github_buttons_say_they_are_working(client, settings):
    folder = make_project(client, settings)
    panel = client.get("/projects/1/git").text
    for form in ("git/github/create", "git/github/link"):
        tag = panel.split(f'hx-post="{link(1)}/{form}"')[1].split(">")[0]
        assert "data-working" in tag and 'hx-disabled-elt="find button[type=submit]"' in tag
    git(folder, "remote", "add", "origin", "https://github.com/me/game.git")
    panel = client.get("/projects/1/git").text
    for action in ("git/push", "git/pull"):
        tag = panel.split(f'hx-post="{link(1)}/{action}"')[1].split(">")[0]
        assert "data-working" in tag and 'hx-disabled-elt="this"' in tag
    assert "data-working" in client.get("/").text.split('hx-post="/projects"')[1].split(">")[0]


def test_open_pull_request_says_it_is_working(client, settings, monkeypatch):
    from app import pulls
    make_project(client, settings)
    git(settings.projects_root / "MyGame", "branch", "feature/x")
    monkeypatch.setattr(pulls, "list_prs", lambda folder: [])
    page = client.get("/projects/1/git/prs").text
    tag = page.split(f'hx-post="{link(1)}/git/prs/open"')[1].split(">")[0]
    assert "data-working" in tag and 'hx-disabled-elt="find button[type=submit]"' in tag



def test_busy_redraw_waits_while_a_panel_request_is_pending(client, settings, monkeypatch):
    make_project(client, settings)
    monkeypatch.setattr(core, "busy", lambda conn, project_id: True)
    panel = client.get("/projects/1/git").text
    assert "every 5s [!document.querySelector('#git .htmx-request')]" in panel


def test_project_page_loads_the_git_panel_script(client, settings):
    make_project(client, settings)
    assert "/static/gitpanel.js" in client.get("/projects/1").text
