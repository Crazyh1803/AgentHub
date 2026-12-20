import json
import subprocess
from contextlib import closing
from pathlib import Path

import pytest

from app import discover, github, main, watch
from app import phone_view
from app import engine
from app import core
from app.db import connect, init_db
from app.projects import ProjectError, delete_project
from conftest import link, uid
from fastapi.testclient import TestClient

GAME = {"name": "game", "label": "Game", "folders": ["src"]}


@pytest.fixture
def conn(tmp_path):
    with closing(connect(tmp_path / "hub.db")) as conn:
        init_db(conn)
        yield conn


def folder_with_files(path: Path) -> Path:
    path.mkdir(parents=True)
    (path / "main.scad").write_text("cube(1);", encoding="utf-8")
    return path


def snapshot(folder: Path) -> list[str]:
    return sorted(str(p.relative_to(folder)) for p in folder.rglob("*"))


# Watch-only projects.

def test_watching_a_folder_adds_a_row_and_writes_nothing(conn, tmp_path):
    folder = folder_with_files(tmp_path / "Coin Display")
    before = snapshot(folder)
    project = watch.add(conn, str(folder), "", "game", "ice")
    row = conn.execute("SELECT * FROM projects WHERE id = ?", (project,)).fetchone()
    assert (row["name"], row["status"], row["watch_only"]) == ("Coin Display", "ice", 1)
    assert snapshot(folder) == before
    with pytest.raises(ProjectError, match="already the project"):
        watch.add(conn, str(folder), "Other", "game")
    with pytest.raises(ProjectError, match="no folder"):
        watch.add(conn, str(tmp_path / "gone"), "", "game")


def test_a_watched_folder_is_never_deleted(conn, tmp_path):
    folder = folder_with_files(tmp_path / "w")
    project = watch.add(conn, str(folder), "W", "game")
    with pytest.raises(ProjectError, match="never deletes"):
        delete_project(conn, project, tmp_path, remove_folder=True)
    delete_project(conn, project, tmp_path)
    assert folder.is_dir() and conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 0


def test_adopt_imports_the_folder_and_keeps_the_card(conn, tmp_path, git_identity):
    folder = folder_with_files(tmp_path / "Coin")
    project = watch.add(conn, str(folder), "Coin", "game", "live")
    conn.execute("UPDATE projects SET next_action = 'Glue', check_days = 30 WHERE id = ?", (project,))
    conn.commit()
    uid = conn.execute("SELECT uid FROM projects WHERE id = ?", (project,)).fetchone()[0]
    assert watch.adopt(conn, project, GAME) == project               # the same row, id and uid
    row = conn.execute("SELECT * FROM projects WHERE id = ?", (project,)).fetchone()
    assert (row["watch_only"], row["status"], row["next_action"], row["check_days"], row["uid"]) ==         (0, "live", "Glue", 30, uid)
    assert (folder / "project.yaml").is_file() and (folder / ".git").is_dir()
    tracked = subprocess.run(["git", "ls-files"], cwd=folder, capture_output=True, text=True).stdout.split()
    assert "project.yaml" in tracked and "main.scad" not in tracked   # what was there stays uncommitted
    assert (folder / "main.scad").is_file()


def test_adopt_takes_any_name_an_import_would(conn, tmp_path, git_identity):
    folder = folder_with_files(tmp_path / "printer.v2")
    project = watch.add(conn, str(folder), "", "game")
    assert watch.adopt(conn, project, GAME) == project


def test_a_failed_adopt_puts_the_watched_row_back(conn, tmp_path, monkeypatch):
    folder = folder_with_files(tmp_path / "Coin")
    project = watch.add(conn, str(folder), "Coin", "game")

    def broken(*args, **kwargs):
        raise ProjectError("git was not found")
    monkeypatch.setattr(watch, "import_project", broken)
    with pytest.raises(ProjectError):
        watch.adopt(conn, project, GAME)
    row = conn.execute("SELECT * FROM projects WHERE id = ?", (project,)).fetchone()
    assert row["watch_only"] == 1 and row["name"] == "Coin"


def test_a_failed_adopt_leaves_no_hub_files(conn, tmp_path, git_identity, monkeypatch):
    folder = folder_with_files(tmp_path / "Coin")
    project = watch.add(conn, str(folder), "Coin", "game")
    before = snapshot(folder)
    real = conn.execute
    from app import projects as projects_module

    def failing_git(git, cwd, *args):
        if args[0] == "commit":
            raise ProjectError("commit refused")
        return subprocess.run([git, *args], cwd=cwd, capture_output=True, check=True)
    monkeypatch.setattr(projects_module, "_git", failing_git)
    with pytest.raises(ProjectError):
        watch.adopt(conn, project, GAME)
    assert snapshot(folder) == before
    assert real("SELECT watch_only FROM projects WHERE id = ?", (project,)).fetchone()[0] == 1


def watched(settings, tmp_path, name="Coin"):
    folder = folder_with_files(tmp_path / name)
    with closing(connect(settings.db_path)) as conn:
        return watch.add(conn, str(folder), name, "game"), folder


def test_the_guard_refuses_work_on_a_watched_folder_but_not_the_board(client, settings, tmp_path):
    project, folder = watched(settings, tmp_path)
    before = snapshot(folder)
    for action in ("tasks", "plans", "pipeline", "git/branch", "upload"):
        response = client.post(f"/projects/{project}/{action}", data={"title": "x", "description": "x"})
        assert response.status_code == 409, action
    (folder / "index.html").write_text("<script>fetch('/projects')</script>", encoding="utf-8")
    before = snapshot(folder)
    for page in ("play/index.html", "git"):
        assert client.get(f"/projects/{project}/{page}").status_code == 409, page
    assert client.get(f"/projects/{project}/health").status_code == 200
    assert client.post(f"/projects/{project}/bucket", data={"bucket": "ice"}).status_code == 200
    assert client.post(f"/projects/{project}/note", data={"field": "breadcrumb", "text": "x"}).status_code == 200
    assert snapshot(folder) == before


def test_the_guard_sees_every_feature_route():
    """RV15: a route moved to app/routes/ is in the list the guard walks."""
    import importlib
    import pkgutil
    import app.routes
    modules = [importlib.import_module(f"app.routes.{info.name}") for info in pkgutil.iter_modules(app.routes.__path__)]
    flat = {(route.path, frozenset(route.methods)) for route in main.app.routes if hasattr(route, "methods")}
    moved = [(route.path, frozenset(route.methods)) for module in modules for route in module.router.routes]
    assert moved and all(route in flat for route in moved)


def test_planner_and_tasks_refuse_a_watched_project_from_the_phone_too(client, settings, tmp_path):
    project, _ = watched(settings, tmp_path)
    with closing(connect(settings.db_path)) as conn:
        row = conn.execute("SELECT * FROM projects WHERE id = ?", (project,)).fetchone()
    scheduled = []
    background = type("B", (), {"add_task": lambda self, *a: scheduled.append(a)})()
    run_id, error = engine.start_planner(background, row, "Build it")
    assert run_id is None and error == core.WATCH_ONLY_ERROR
    run_id, plan = engine._start_task(background, row, engine.task_form("Build it", agent="fake"))
    assert run_id is None and plan["error"] == core.WATCH_ONLY_ERROR
    assert scheduled == []
    with closing(connect(settings.db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0] == 0
    assert all(p.id != project for p in phone_view.phone_hub().projects())


def test_a_watched_projects_page_offers_make_it_a_hub_project(client, settings, tmp_path):
    project, _ = watched(settings, tmp_path)
    page = client.get(f"/projects/{project}").text
    assert "Make it a hub project" in page and 'name="title"' not in page
    settings_page = client.get(f"/settings?tab=project&project={uid(project)}").text
    assert "delete_folder" not in settings_page and "only forgets it" in settings_page


def test_adopt_route_makes_a_hub_project(client, settings, tmp_path):
    project, folder = watched(settings, tmp_path)
    response = client.post(f"/projects/{project}/adopt", data={"type": "game"})
    assert response.headers["HX-Redirect"].startswith("/projects/")
    assert (folder / "project.yaml").is_file()
    assert client.post("/projects/999/adopt", data={"type": "game"}).status_code == 404
    other, _ = watched(settings, tmp_path, "Other")
    assert "Pick a project type." in client.post(f"/projects/{other}/adopt", data={"type": "ideas"}).text
    assert response.headers["HX-Redirect"] == link(project)      # the same card, by its uid
    assert "already a hub project" in client.post(f"/projects/{project}/adopt", data={"type": "game"}).text


# Discovery.

def test_folders_lists_new_folders_only(tmp_path):
    root = tmp_path / "Coding"
    for name in ("Alpha", "beta", ".hidden", "node_modules", "Alpha.worktrees", "Taken"):
        (root / name).mkdir(parents=True)
    (root / "notes.txt").write_text("", encoding="utf-8")
    (root / "beta" / ".git").mkdir()
    (root / "beta" / ".git" / "config").write_text(
        '[remote "origin"]\n\turl = git@github.com:Me/Beta.git\n', encoding="utf-8")
    found = discover.folders([str(root)], [str(root / "Taken")])
    assert [(f["name"], f["slug"]) for f in found] == [("Alpha", None), ("beta", "me/beta")]


def test_roots_are_saved_locally(tmp_path):
    path = tmp_path / "workbench.yaml"
    path.write_text("cap: 3   # keep me\n", encoding="utf-8")
    assert discover.load_roots(path) == list(discover.DEFAULT_ROOTS)
    discover.save_roots(["~/Coding", "D:\\Projects"], path)
    discover.save_roots(["D:\\Projects"], path)
    assert path.read_text(encoding="utf-8") == "cap: 3   # keep me\n"
    assert discover.load_roots(path) == ["D:\\Projects"]
    (tmp_path / "workbench.local.yaml").unlink()
    path.write_text("scan_roots: 5\n", encoding="utf-8")
    assert discover.load_roots(path) == list(discover.DEFAULT_ROOTS)


def test_check_root_needs_an_existing_absolute_folder(tmp_path):
    assert discover.check_root(f'  "{tmp_path}" ') == str(tmp_path)
    for bad in ("", "relative/dir", str(tmp_path / "gone")):
        with pytest.raises(ValueError):
            discover.check_root(bad)


def gh_answer(monkeypatch, rows, calls=None):
    def fake(args, cwd, check=True):
        if calls is not None:
            calls.append(args)
        return subprocess.CompletedProcess(args, 0, json.dumps(rows), "")
    monkeypatch.setattr(github, "_gh", fake)


def test_repos_drops_archived_and_unmapped_drops_known(monkeypatch):
    gh_answer(monkeypatch, [
        {"nameWithOwner": "Me/Old", "url": "u1", "pushedAt": "2026-01-01", "isPrivate": False, "isArchived": False},
        {"nameWithOwner": "Me/New", "url": "u2", "pushedAt": "2026-12-01", "isPrivate": True, "isArchived": False},
        {"nameWithOwner": "Me/Gone", "url": "u3", "pushedAt": "2026-06-01", "isArchived": True},
    ])
    found = discover.repos()
    assert [r["slug"] for r in found] == ["Me/New", "Me/Old"]
    assert [r["slug"] for r in discover.unmapped(found, {"me/new"})] == ["Me/Old"]


def test_clone_checks_the_name_and_the_target(tmp_path, monkeypatch):
    calls = []
    gh_answer(monkeypatch, [], calls)
    for bad in ("nope", "../x/y", "a/b c"):
        with pytest.raises(ValueError):
            discover.clone(bad, str(tmp_path))
    (tmp_path / "Taken").mkdir()
    with pytest.raises(ValueError, match="already exists"):
        discover.clone("Me/Taken", str(tmp_path))
    assert discover.clone("Me/Game", str(tmp_path)) == tmp_path / "Game"
    assert calls == [["repo", "clone", "Me/Game", str(tmp_path / "Game"), "--", "--quiet"]]


@pytest.fixture
def one_root(tmp_path, monkeypatch):
    root = tmp_path / "Coding"
    root.mkdir()
    config = tmp_path / "workbench.yaml"
    config.write_text(f"scan_roots: [{json.dumps(str(root))}]\n", encoding="utf-8")
    monkeypatch.setattr(discover, "CONFIG_FILE", config)
    gh_answer(monkeypatch, [])
    return root


def test_drawer_lists_and_watches_a_found_folder(client, one_root):
    folder_with_files(one_root / "Printer Mod")
    drawer = client.get("/discover").text
    assert "Printer Mod" in drawer and "GitHub repos not here" in drawer
    response = client.post("/discover/watch", data={"path": str(one_root / "Printer Mod"), "name": "Printer Mod",
                                                    "type": "game", "bucket": "ice"})
    assert response.headers["HX-Trigger"] == "projects-changed"
    assert "Added Printer Mod." in response.text
    bar = client.get("/sidebar").text          # On ice is in the project bar (B1)
    assert 'data-group="on-ice"' in bar and "Printer Mod" in bar


def test_drawer_watches_only_folders_it_offers(client, one_root, tmp_path):
    elsewhere = folder_with_files(tmp_path / "Elsewhere")
    response = client.post("/discover/watch", data={"path": str(elsewhere), "type": "game"})
    assert "not one the drawer offers" in response.text


def test_drawer_says_when_github_cannot_be_asked(client, one_root, monkeypatch):
    def signed_out(args, cwd, check=True):
        raise github.GitHubError("gh is not signed in")
    monkeypatch.setattr(github, "_gh", signed_out)
    assert "GitHub could not be asked: gh is not signed in" in client.get("/discover").text


def test_settings_adds_and_removes_scan_roots(client, one_root, tmp_path):
    extra = tmp_path / "Prints"
    extra.mkdir()
    assert str(extra) in client.post("/settings/scan-roots/add", data={"root": str(extra)}).text
    assert "already in the list" in client.post("/settings/scan-roots/add", data={"root": str(extra)}).text
    assert "There is no folder" in client.post("/settings/scan-roots/add", data={"root": str(tmp_path / "x")}).text
    page = client.post("/settings/scan-roots/remove", data={"root": str(extra)}).text
    assert str(extra) not in page
    assert discover.load_roots() == [str(one_root)]
    assert "folders to look in" in client.get("/settings").text


# Second review round.

def test_the_guard_sees_every_spelling_of_a_project_id(client, settings, tmp_path):
    project, folder = watched(settings, tmp_path)
    (folder / "index.html").write_text("<p>repo page</p>", encoding="utf-8")
    raw = TestClient(main.app)          # no id-to-uid help: the real links
    assert raw.get(f"{link(project)}/play/index.html").status_code == 409
    assert raw.post(f"{link(project)}/tasks", data={"title": "x"}).status_code == 409
    # Any spelling of the id is refused before routing (app/uid_paths.py).
    for spelling in (f"{project}", f"0{project}", f"+{project}", f"%2B{project}", f"%20{project}", f"{project}.0"):
        assert raw.get(f"/projects/{spelling}/play/index.html").status_code == 404, spelling
        assert raw.post(f"/projects/{spelling}/tasks", data={"title": "x"}).status_code == 404, spelling


def test_saving_roots_replaces_a_block_list_whole(tmp_path):
    path = tmp_path / "workbench.local.yaml"      # edited by hand
    path.write_text("cap: 3\nscan_roots:\n  - ~/Old\n  - ~/Older\ncadences: [30]\n", encoding="utf-8")
    discover.save_roots(["~/New"], tmp_path / "workbench.yaml")
    assert discover.load_roots(tmp_path / "workbench.yaml") == ["~/New"]
    text = path.read_text(encoding="utf-8")
    assert "Old" not in text and "cadences: [30]" in text and "cap: 3" in text


def test_import_refuses_a_git_folder_git_cannot_read(conn, tmp_path, git_identity):
    folder = folder_with_files(tmp_path / "Broken")
    (folder / ".git").mkdir()
    (folder / ".git" / "precious").write_text("keep", encoding="utf-8")
    project = watch.add(conn, str(folder), "", "game")
    with pytest.raises(ProjectError, match="can't read"):
        watch.adopt(conn, project, GAME)
    assert (folder / ".git" / "precious").read_text(encoding="utf-8") == "keep"
