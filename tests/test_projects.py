import subprocess
from contextlib import closing

import pytest
import yaml

from app.db import connect, init_db
from app.projects import (
    ProjectError,
    create_project,
    list_projects,
    load_types,
    set_pinned,
    sidebar_groups,
    sidebar_projects,
)
from app.settings import ROOT

TYPES = load_types(ROOT / "types")


@pytest.fixture
def conn(settings, git_identity):
    settings.projects_root.mkdir()
    with closing(connect(settings.db_path)) as conn:
        init_db(conn)
        yield conn


def git(folder, *args):
    result = subprocess.run(["git", *args], cwd=folder, capture_output=True, text=True)
    return result.stdout.strip()


def test_load_types_reads_the_templates():
    assert set(TYPES) == {"game", "utility", "3d-print", "social", "website", "ideas", "sketchbook", "hub"}
    assert TYPES["game"]["label"] == "Game"
    assert "scad" in TYPES["3d-print"]["folders"]


def test_game_project_gets_the_right_folders_and_files(conn, settings):
    folder = create_project(conn, settings.projects_root, TYPES["game"], "MyGame", "A small roguelike")

    assert folder == settings.projects_root / "MyGame"
    for sub in ("src", "assets/models", "assets/textures", "assets/audio", "notes", "runs"):
        assert (folder / sub).is_dir()
    assert (folder / "decisions.md").read_text(encoding="utf-8") == ""

    data = yaml.safe_load((folder / "project.yaml").read_text(encoding="utf-8"))
    assert data["name"] == "MyGame"
    assert data["type"] == "game"
    assert data["status"] == "active"
    assert data["goal"] == "A small roguelike"
    assert {"stack", "conventions", "created"} <= set(data)


def test_every_project_gets_notes_assets_and_runs(conn, settings):
    folder = create_project(conn, settings.projects_root, TYPES["3d-print"], "Bracket")
    for sub in ("scad", "stl", "gcode", "photos", "notes", "assets", "runs"):
        assert (folder / sub).is_dir()


def test_project_is_a_git_repo_with_one_clean_commit(conn, settings):
    folder = create_project(conn, settings.projects_root, TYPES["utility"], "Tool")
    assert git(folder, "log", "--format=%s") == "hub: create project Tool"
    assert git(folder, "status", "--porcelain") == ""
    tracked = git(folder, "ls-files").splitlines()
    assert "project.yaml" in tracked
    assert "src/.gitkeep" in tracked


def test_project_row_is_recorded(conn, settings):
    folder = create_project(conn, settings.projects_root, TYPES["game"], "  MyGame  ")
    (row,) = list_projects(conn)
    assert (row["name"], row["type"], row["status"]) == ("MyGame", "game", "parked")
    assert row["path"] == str(folder)


def test_newest_project_is_listed_first(conn, settings):
    create_project(conn, settings.projects_root, TYPES["game"], "First")
    create_project(conn, settings.projects_root, TYPES["game"], "Second")
    assert [row["name"] for row in list_projects(conn)] == ["Second", "First"]


def test_existing_folder_is_rejected_and_left_alone(conn, settings):
    existing = settings.projects_root / "Taken"
    existing.mkdir()
    with pytest.raises(ProjectError, match="already exists"):
        create_project(conn, settings.projects_root, TYPES["game"], "Taken")
    assert list(existing.iterdir()) == []
    assert list_projects(conn) == []


@pytest.mark.parametrize("name", ["", "   ", "../escape", "a/b", "a\\b", "-dash", "bad:name", "x" * 64])
def test_unsafe_names_are_rejected(conn, settings, name):
    with pytest.raises(ProjectError, match="Name must"):
        create_project(conn, settings.projects_root, TYPES["game"], name)
    assert list(settings.projects_root.iterdir()) == []


def test_missing_git_identity_is_explained_before_anything_is_created(conn, settings, monkeypatch, tmp_path):
    for name in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
        monkeypatch.delenv(name)
    empty_config = tmp_path / "gitconfig"
    empty_config.write_text("[user]\n\tuseConfigOnly = true\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty_config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")

    with pytest.raises(ProjectError, match="Git does not know who you are"):
        create_project(conn, settings.projects_root, TYPES["utility"], "Tool")
    assert not (settings.projects_root / "Tool").exists()


def test_a_failed_creation_leaves_no_folder_so_the_name_can_be_reused(conn, settings, monkeypatch):
    from app import projects

    real_git = projects._git

    def failing_commit(git_exe, folder, *args):
        if args[0] == "commit":
            raise ProjectError("git commit failed")
        real_git(git_exe, folder, *args)

    monkeypatch.setattr(projects, "_git", failing_commit)
    with pytest.raises(ProjectError, match="git commit failed"):
        create_project(conn, settings.projects_root, TYPES["utility"], "Tool")
    assert not (settings.projects_root / "Tool").exists()
    assert list_projects(conn) == []

    monkeypatch.setattr(projects, "_git", real_git)
    assert create_project(conn, settings.projects_root, TYPES["utility"], "Tool").is_dir()


def test_delete_keeps_the_folder_unless_asked(conn, settings):
    from app.projects import delete_project
    from app.runs import create_task, start_run

    folder = create_project(conn, settings.projects_root, TYPES["game"], "Keep")
    start_run(conn, create_task(conn, 1, "t", "", "code", "auto"), "codex")
    delete_project(conn, 1, settings.projects_root)
    assert list_projects(conn) == []
    assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0     # cascaded
    assert (folder / "project.yaml").is_file()


def test_delete_can_remove_the_folder_too(conn, settings):
    from app.projects import delete_project

    folder = create_project(conn, settings.projects_root, TYPES["game"], "Gone")
    delete_project(conn, 1, settings.projects_root, remove_folder=True)
    assert not folder.exists()       # including git's read-only objects
    assert list_projects(conn) == []


def test_delete_never_removes_a_folder_outside_the_projects_root(conn, settings, tmp_path):
    from app.projects import delete_project

    outside = tmp_path / "elsewhere"
    outside.mkdir()
    conn.execute(
        "INSERT INTO projects (name, type, path, created_at) VALUES ('X', 'game', ?, 'now')",
        (str(outside),),
    )
    with pytest.raises(ProjectError, match="outside"):
        delete_project(conn, 1, settings.projects_root, remove_folder=True)
    assert outside.is_dir()
    assert len(list_projects(conn)) == 1


def make_folder(tmp_path, name="Existing"):
    folder = tmp_path / "elsewhere" / name
    (folder / "src").mkdir(parents=True)
    (folder / "src" / "main.py").write_text("print('hi')\n", encoding="utf-8")
    return folder


def test_import_a_plain_folder_adds_what_is_missing_and_a_repo(conn, tmp_path):
    from app.projects import import_project

    folder = make_folder(tmp_path)
    assert import_project(conn, TYPES["utility"], f'"{folder}"', goal="Old tool") == folder.resolve()
    for sub in ("notes", "assets", "runs"):
        assert (folder / sub).is_dir()
    data = yaml.safe_load((folder / "project.yaml").read_text(encoding="utf-8"))
    assert (data["name"], data["type"], data["goal"]) == ("Existing", "utility", "Old tool")
    assert git(folder, "log", "--format=%s") == "hub: add project Existing"
    assert git(folder, "status", "--porcelain") == ""
    (row,) = list_projects(conn)
    assert row["path"] == str(folder.resolve())


def test_import_a_repo_commits_only_the_files_it_adds(conn, tmp_path):
    from app.projects import import_project

    folder = make_folder(tmp_path)
    (folder / "project.yaml").write_text("name: Mine\n", encoding="utf-8")
    for args in (["init"], ["add", "-A"], ["commit", "-m", "mine"]):
        subprocess.run(["git", *args], cwd=folder, capture_output=True, check=True)
    (folder / "src" / "main.py").write_text("print('work in progress')\n", encoding="utf-8")
    (folder / "staged.txt").write_text("staged\n", encoding="utf-8")
    git(folder, "add", "staged.txt")

    import_project(conn, TYPES["game"], str(folder), name="Renamed")

    assert (folder / "project.yaml").read_text(encoding="utf-8") == "name: Mine\n"    # left alone
    assert git(folder, "log", "--format=%s").splitlines() == ["hub: add project files for Renamed", "mine"]
    committed = git(folder, "show", "--name-only", "--format=", "HEAD").splitlines()
    assert sorted(committed) == ["STATE.md", "assets/.gitkeep", "decisions.md", "notes/.gitkeep", "runs/.gitkeep"]
    status = git(folder, "status", "--porcelain")
    assert "M src/main.py" in status and "A  staged.txt" in status     # the user's work untouched
    assert list_projects(conn)[0]["name"] == "Renamed"


@pytest.mark.parametrize("text, message", [
    ("", "full path"),
    ("relative/path", "full path"),
])
def test_import_needs_a_full_path(conn, text, message):
    from app.projects import import_project

    with pytest.raises(ProjectError, match=message):
        import_project(conn, TYPES["game"], text)


def test_import_refuses_missing_duplicate_and_nested_folders(conn, settings, tmp_path):
    from app.projects import import_project

    with pytest.raises(ProjectError, match="There is no folder"):
        import_project(conn, TYPES["game"], str(tmp_path / "nope"))

    made = create_project(conn, settings.projects_root, TYPES["game"], "MyGame")
    with pytest.raises(ProjectError, match="already the project 'MyGame'"):
        import_project(conn, TYPES["game"], str(made), name="Other")
    with pytest.raises(ProjectError, match="already a project named"):
        import_project(conn, TYPES["game"], str(make_folder(tmp_path)), name="mygame")
    with pytest.raises(ProjectError, match="inside the git repo"):
        import_project(conn, TYPES["game"], str(made / "src"))


def test_a_failed_import_removes_what_it_added(conn, tmp_path, monkeypatch):
    from app import projects

    folder = make_folder(tmp_path)

    def broken_git(git, cwd, *args):
        raise ProjectError("git broke")

    monkeypatch.setattr(projects, "_git", broken_git)
    with pytest.raises(ProjectError, match="git broke"):
        projects.import_project(conn, TYPES["game"], str(folder))
    assert sorted(p.name for p in folder.iterdir()) == ["src"]
    assert list_projects(conn) == []


def _add_task(conn, project_id, status, created_at):
    conn.execute(
        "INSERT INTO tasks (project_id, title, type, status, created_at) VALUES (?, 't', 'code', ?, ?)",
        (project_id, status, created_at),
    )


def test_sidebar_lists_pinned_first_then_most_recently_active(conn, settings):
    for name in ("Old", "Busy", "New"):
        create_project(conn, settings.projects_root, TYPES["game"], name)
    conn.execute("UPDATE projects SET created_at = '2026-01-0' || id")   # Old=1, Busy=2, New=3
    _add_task(conn, 2, "done", "2026-02-01T00:00:00+00:00")             # Busy is the latest active
    assert [row["name"] for row in sidebar_projects(conn)] == ["Busy", "New", "Old"]

    set_pinned(conn, 1, True)
    assert [row["name"] for row in sidebar_projects(conn)] == ["Old", "Busy", "New"]
    set_pinned(conn, 1, False)
    assert sidebar_projects(conn)[0]["name"] == "Busy"


def test_sidebar_state_is_the_latest_task_status(conn, settings):
    create_project(conn, settings.projects_root, TYPES["game"], "Quiet")
    create_project(conn, settings.projects_root, TYPES["game"], "Broken")
    _add_task(conn, 2, "done", "2026-02-01T00:00:00+00:00")
    _add_task(conn, 2, "failed", "2026-02-02T00:00:00+00:00")
    states = {row["name"]: row["state"] for row in sidebar_projects(conn)}
    assert states == {"Quiet": None, "Broken": "failed"}


def test_sidebar_groups_follow_the_type_group_and_order(conn, settings):
    types = {
        "game": {"group": "Games", "group_order": 1},
        "utility": {"group": "Apps", "group_order": 2},
        "3d-print": {"group": "Print & model", "group_order": 3},
    }
    rows = [{"name": "Rack", "type": "3d-print"}, {"name": "Sammy", "type": "game"},
            {"name": "Team", "type": "utility"}, {"name": "Gone", "type": "deleted-type"},
            {"name": "Racer", "type": "game"}]
    groups = sidebar_groups(rows, types)
    assert [(g["key"], g["label"]) for g in groups] == [
        ("games", "Games"), ("apps", "Apps"), ("print-model", "Print & model"), ("other", "Other")]
    assert [row["name"] for row in groups[0]["items"]] == ["Sammy", "Racer"]   # order of rows kept
    assert [row["name"] for row in groups[3]["items"]] == ["Gone"]


def test_the_shipped_types_each_name_a_sidebar_group():
    assert {t["name"]: t["group"] for t in TYPES.values()} == {
        "game": "Games", "utility": "Apps", "3d-print": "Print & model",
        "social": "Social & web", "website": "Social & web", "ideas": "Notebook", "sketchbook": "Notebook",
        "hub": "Notebook"}


def test_social_and_website_share_a_sidebar_group_and_carry_conventions():
    assert TYPES["social"]["group"] == TYPES["website"]["group"] == "Social & web"
    assert "publish-record.md" in TYPES["social"]["conventions"]
    assert "sitemap.xml" in TYPES["website"]["conventions"]
    assert "posts" in TYPES["social"]["folders"]
