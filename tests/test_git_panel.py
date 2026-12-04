import subprocess

from app import main


def git(folder, *args):
    return subprocess.run(["git", *args], cwd=folder, capture_output=True, text=True).stdout.strip()


def make_project(client, settings):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    return settings.projects_root / "MyGame"


def test_project_page_has_a_git_tab(client, settings):
    make_project(client, settings)
    page = client.get("/projects/1")
    assert 'data-tab="git"' in page.text
    assert 'hx-get="/projects/1/git"' in page.text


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
    response = client.post("/projects/1/git/branch", data={"name": "feature/menu"})
    assert "Created and switched to feature/menu" in response.text
    assert git(folder, "branch", "--show-current") == "feature/menu"

    response = client.post("/projects/1/git/switch", data={"name": first})
    assert git(folder, "branch", "--show-current") == first

    response = client.post("/projects/1/git/delete", data={"name": "feature/menu"})
    assert "Deleted feature/menu" in response.text
    assert "feature/menu" not in git(folder, "branch")


def test_a_refusal_is_shown_in_the_panel(client, settings):
    make_project(client, settings)
    response = client.post("/projects/1/git/branch", data={"name": "bad name"})
    assert 'class="error"' in response.text and "not a valid branch name" in response.text


def test_busy_project_keeps_its_branch(client, settings, monkeypatch):
    folder = make_project(client, settings)
    monkeypatch.setattr(main, "_busy", lambda conn, project_id: True)
    response = client.post("/projects/1/git/branch", data={"name": "feature/x"})
    assert "in progress" in response.text
    assert "feature/x" not in git(folder, "branch")
    assert "disabled" in client.get("/projects/1/git").text
