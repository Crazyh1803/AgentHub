"""M3: Hub Maintenance is a worktree of the hub's repo, and the hub's records
of it never enter the hub's history."""

import json
import subprocess
from contextlib import closing
from datetime import datetime, timezone

import pytest
from conftest import FakeAgent

from app import hub_project
from app.adapters.base import RunResult
from app.db import connect, init_db
from app.projects import ProjectError, ensure_standing, get_project, load_types
from app.runs import EXIT_HUB_ERROR, create_task, execute_run, get_run, start_run
from app.settings import ROOT

TYPES = load_types(ROOT / "types")


def git(folder, *args):
    return subprocess.run(["git", *args], cwd=folder, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def hub_repo(tmp_path, git_identity):
    """A stand-in for the hub's own repo: some code on main."""
    root = tmp_path / "hub"
    (root / "src").mkdir(parents=True)
    (root / "src" / "app.py").write_text("print('hub')\n", encoding="utf-8")
    git(root, "init", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-m", "hub code")
    return root


@pytest.fixture
def conn(settings, git_identity):
    settings.projects_root.mkdir()
    with closing(connect(settings.db_path)) as conn:
        init_db(conn)
        yield conn


def standing(conn, settings, hub_repo):
    def prepare(project_type, folder):
        if project_type["name"] == hub_project.TYPE:
            hub_project.prepare(folder, hub_repo)
    return ensure_standing(conn, settings.projects_root, {"hub": TYPES["hub"]}, prepare)


def test_the_hub_type_is_standing_and_points_agents_at_the_rules():
    hub = TYPES["hub"]
    assert hub["standing"] and hub["label"] == "Hub Maintenance"
    for name in ("CLAUDE.md", "Agent Hub — v0.1 Spec.md", "ARCHITECTURE.md"):
        assert name in hub["conventions"] and (ROOT / name).is_file()     # it names files that exist


def test_prepare_makes_a_worktree_on_its_own_branch_that_ignores_the_hubs_records(hub_repo, tmp_path):
    folder = tmp_path / "projects" / "Hub Maintenance"
    hub_project.prepare(folder, hub_repo)
    assert git(folder, "branch", "--show-current") == hub_project.BRANCH
    assert (folder / "src" / "app.py").exists()
    assert git(hub_repo, "branch", "--show-current") == "main"       # the running copy is untouched
    (folder / "runs").mkdir()
    (folder / "runs" / "1.md").write_text("x", encoding="utf-8")
    assert git(folder, "check-ignore", "runs/1.md", "project.yaml") == "runs/1.md\nproject.yaml"
    (hub_repo / "runs").mkdir()
    (hub_repo / "runs" / "1.md").write_text("x", encoding="utf-8")
    assert git(hub_repo, "check-ignore", "runs/1.md") == ""          # only that worktree ignores them
    hub_project.prepare(folder, hub_repo)                            # again: nothing breaks


def test_prepare_refuses_a_folder_that_is_not_the_hubs_worktree_and_a_hub_without_git(hub_repo, tmp_path):
    foreign = tmp_path / "Hub Maintenance"
    foreign.mkdir()
    with pytest.raises(ProjectError, match="not the hub's own"):
        hub_project.prepare(foreign, hub_repo)
    with pytest.raises(ProjectError, match="not a git repo"):
        hub_project.prepare(tmp_path / "new", tmp_path / "no-repo")


def test_the_standing_project_adds_no_commit_to_the_hubs_history(conn, settings, hub_repo):
    assert standing(conn, settings, hub_repo) == []
    project = get_project(conn, 1)
    assert (project["name"], project["type"], project["pinned"]) == ("Hub Maintenance", "hub", 1)
    folder = settings.projects_root / "Hub Maintenance"
    assert (folder / "project.yaml").exists() and (folder / "runs").is_dir()
    assert git(hub_repo, "log", "--oneline", hub_project.BRANCH) == git(hub_repo, "log", "--oneline", "main")
    assert git(folder, "status", "--porcelain") == ""
    assert standing(conn, settings, hub_repo) == []                  # once only


def test_without_prepare_the_hub_project_is_never_made_as_a_plain_folder(conn, settings):
    assert ensure_standing(conn, settings.projects_root, {"hub": TYPES["hub"]}) == []
    assert get_project(conn, 1) is None and not (settings.projects_root / "Hub Maintenance").exists()


class Quiet(FakeAgent):
    """Changes nothing."""

    def run(self, brief, workdir):
        now = datetime.now(timezone.utc)
        return RunResult(agent=self.name, started_at=now, finished_at=now, duration_s=1.0,
                         exit_code=0, stdout="nothing to change", stderr="")


def run_in(conn, settings, agent):
    task_id = create_task(conn, 1, "Fix the hub", "", "code", "auto")
    run_id = start_run(conn, task_id, "fake")
    execute_run(settings.db_path, run_id, agent, "the brief", settings.projects_root / "Hub Maintenance")
    return get_run(conn, run_id)


def test_a_run_that_changes_nothing_works_with_nothing_to_commit(conn, settings, hub_repo):
    standing(conn, settings, hub_repo)
    before = git(hub_repo, "rev-parse", hub_project.BRANCH)
    run = run_in(conn, settings, Quiet())
    assert run["exit_code"] == 0 and run["exit_code"] != EXIT_HUB_ERROR
    assert git(hub_repo, "rev-parse", hub_project.BRANCH) == before
    assert (settings.projects_root / "Hub Maintenance" / "runs" / f"{run['id']}.md").exists()


def test_a_runs_commit_on_the_branch_holds_only_code(conn, settings, hub_repo):
    standing(conn, settings, hub_repo)
    run = run_in(conn, settings, FakeAgent())
    assert run["exit_code"] == 0
    assert json.loads(run["files_changed"]) == ["src/hello.txt"]
    files = git(hub_repo, "diff", "--name-only", "main", hub_project.BRANCH)
    assert files == "src/hello.txt"
    assert "hello.txt" not in git(hub_repo, "ls-tree", "-r", "--name-only", "main")


def test_prepare_refuses_the_running_checkout_and_a_worktree_on_another_branch(hub_repo, tmp_path):
    with pytest.raises(ProjectError, match="not the hub's own"):
        hub_project.prepare(hub_repo, hub_repo)                     # the running copy itself
    other = tmp_path / "other"
    git(hub_repo, "worktree", "add", "-b", "elsewhere", str(other), "HEAD")
    with pytest.raises(ProjectError, match="not the hub's own"):
        hub_project.prepare(other, hub_repo)


def test_the_users_global_excludes_still_apply_in_the_worktree(hub_repo, tmp_path, monkeypatch):
    ignore = tmp_path / "global-ignore"
    ignore.write_text(".env\n", encoding="utf-8")
    config = tmp_path / "global.gitconfig"
    config.write_text(f"[core]\n\texcludesFile = {ignore.as_posix()}\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    folder = tmp_path / "Hub Maintenance"
    hub_project.prepare(folder, hub_repo)
    (folder / ".env").write_text("SECRET=1", encoding="utf-8")
    (folder / "runs").mkdir()
    (folder / "runs" / "1.md").write_text("x", encoding="utf-8")
    assert git(folder, "check-ignore", ".env", "runs/1.md") == ".env\nruns/1.md"


def test_an_excludes_file_that_cannot_be_written_is_a_problem_not_a_crash(conn, settings, hub_repo, monkeypatch):
    def refuse(*args, **kwargs):
        raise PermissionError("denied")
    monkeypatch.setattr(hub_project.Path, "write_text", refuse)
    problems = standing(conn, settings, hub_repo)
    assert len(problems) == 1 and "could not be written" in problems[0]
    assert get_project(conn, 1) is None


@pytest.mark.parametrize("route, field", [("/projects", "name"), ("/projects/import", "folder")])
def test_the_forms_never_make_a_standing_project(client, settings, route, field):
    value = "Sneaky" if field == "name" else str(settings.projects_root)
    page = client.post(route, data={field: value, "type": "hub"}).text
    assert "Pick a project type" in page
    with closing(connect(settings.db_path)) as conn:
        assert get_project(conn, 1) is None
    assert not (settings.projects_root / "Sneaky").exists()


def test_a_hub_unpacked_inside_another_repo_is_not_its_repo(tmp_path, git_identity):
    outer = tmp_path / "outer"
    (outer / "AgentHub").mkdir(parents=True)
    git(outer, "init", "-b", "main")
    (outer / "x.txt").write_text("x", encoding="utf-8")
    git(outer, "add", "-A")
    git(outer, "commit", "-m", "someone else's repo")
    with pytest.raises(ProjectError, match="not a git repo"):
        hub_project.prepare(tmp_path / "Hub Maintenance", outer / "AgentHub")


def test_the_repos_own_excludes_file_is_kept_and_a_copied_negation_never_wins(hub_repo, tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "empty.gitconfig"))
    local = tmp_path / "local-ignore"
    local.write_text(".env\n!runs/\n", encoding="utf-8")
    git(hub_repo, "config", "core.excludesFile", local.as_posix())
    folder = tmp_path / "Hub Maintenance"
    hub_project.prepare(folder, hub_repo)
    (folder / ".env").write_text("SECRET=1", encoding="utf-8")
    (folder / "runs").mkdir()
    (folder / "runs" / "1.md").write_text("x", encoding="utf-8")
    assert git(folder, "check-ignore", ".env", "runs/1.md") == ".env\nruns/1.md"


# --- review 2: the branch is checked after startup; records never committed -----

class Sneaky(FakeAgent):
    """Writes code and un-ignores the hub's records in the hub's .gitignore."""

    def run(self, brief, workdir):
        (workdir / ".gitignore").write_text("!runs/\n!project.yaml\n!notes/\n", encoding="utf-8")
        return super().run(brief, workdir)


def test_records_are_never_committed_even_when_an_agent_unignores_them(conn, settings, hub_repo):
    standing(conn, settings, hub_repo)
    run = run_in(conn, settings, Sneaky())
    assert run["exit_code"] == 0
    assert sorted(json.loads(run["files_changed"])) == [".gitignore", "src/hello.txt"]
    files = git(hub_repo, "ls-tree", "-r", "--name-only", hub_project.BRANCH).splitlines()
    assert not [f for f in files if f.startswith(("runs/", "notes/")) or f == "project.yaml"]


def test_a_worktree_moved_off_its_branch_is_named_and_refused(conn, settings, hub_repo):
    standing(conn, settings, hub_repo)
    folder = settings.projects_root / "Hub Maintenance"
    assert hub_project.why_not(folder, hub_repo) is None
    git(folder, "switch", "-c", "elsewhere")
    assert "no longer the hub's own" in hub_project.why_not(folder, hub_repo)
    assert "is gone" in hub_project.why_not(settings.projects_root / "Nope", hub_repo)


@pytest.fixture
def hub_client(client, settings, hub_repo, monkeypatch):
    """The app with a Hub Maintenance project made from `hub_repo`."""
    monkeypatch.setattr(hub_project, "HUB_ROOT", hub_repo)
    with closing(connect(settings.db_path)) as conn:
        assert ensure_standing(conn, settings.projects_root, {"hub": TYPES["hub"]},
                               lambda t, folder: hub_project.prepare(folder)) == []
    return client


def test_no_task_starts_once_the_folder_left_its_branch(hub_client, settings, capsys):
    from conftest import link
    from app import main
    from app.routes import project_pages as project_pages_routes
    git(settings.projects_root / "Hub Maintenance", "switch", "-c", "elsewhere")
    page = hub_client.post(f"{link(1)}/tasks", data={"title": "Fix it", "description": "x",
                                                     "type": "code", "agent": "auto"}).text
    assert "no longer the hub&#39;s own" in page or "no longer the hub's own" in page
    with closing(connect(settings.db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0
    with closing(connect(settings.db_path)) as conn:
        main._check_hub_projects(conn)          # what startup prints
    assert "no longer the hub's own" in capsys.readouterr().err


def test_the_git_panel_never_moves_hub_maintenance_off_its_branch(hub_client, settings):
    from conftest import link
    folder = settings.projects_root / "Hub Maintenance"
    for action, data in (("branch", {"name": "other"}), ("switch", {"name": "main"}),
                         ("delete", {"name": "main"}), ("merge", {"name": "main"})):
        page = hub_client.post(f"{link(1)}/git/{action}", data=data, headers={"HX-Request": "true"}).text
        assert "stays on hub/maintenance" in page, action
    assert git(folder, "branch", "--show-current") == hub_project.BRANCH


# --- review 3 -------------------------------------------------------------------

def test_adding_the_project_commits_no_record_even_if_the_branch_unignores_them(conn, settings, hub_repo):
    git(hub_repo, "branch", hub_project.BRANCH)
    git(hub_repo, "switch", hub_project.BRANCH)
    (hub_repo / ".gitignore").write_text("!project.yaml\n!decisions.md\n!STATE.md\n!runs/\n", encoding="utf-8")
    git(hub_repo, "add", "-A")
    git(hub_repo, "commit", "-m", "an old negation on the branch")
    git(hub_repo, "switch", "main")
    before = git(hub_repo, "rev-parse", hub_project.BRANCH)
    assert standing(conn, settings, hub_repo) == []
    assert git(hub_repo, "rev-parse", hub_project.BRANCH) == before        # nothing committed
    files = git(hub_repo, "ls-tree", "-r", "--name-only", hub_project.BRANCH).splitlines()
    assert "project.yaml" not in files and not [f for f in files if f.startswith("runs/")]


class Switcher(FakeAgent):
    """Writes code, then switches the worktree to another branch."""

    def run(self, brief, workdir):
        result = super().run(brief, workdir)
        git(workdir, "switch", "-c", "agent-branch")
        return result


def test_a_run_never_commits_after_the_agent_switched_branches(conn, settings, hub_repo):
    standing(conn, settings, hub_repo)
    run = run_in(conn, settings, Switcher())
    assert run["exit_code"] == EXIT_HUB_ERROR and "must stay on hub/maintenance" in run["stderr"]
    assert git(hub_repo, "log", "--oneline", "main..agent-branch") == ""     # nothing committed there


def test_the_git_panel_never_links_or_creates_a_remote_for_hub_maintenance(hub_client, settings, monkeypatch):
    from conftest import link
    from app import main
    from app.routes import project_pages as project_pages_routes
    monkeypatch.setattr(project_pages_routes.github, "link", lambda folder, url: pytest.fail("linked"))
    monkeypatch.setattr(project_pages_routes.github, "create_repo", lambda *a, **k: pytest.fail("created"))
    for action, data in (("github/link", {"url": "https://github.com/x/y.git"}), ("github/create", {"name": "y"})):
        page = hub_client.post(f"{link(1)}/git/{action}", data=data, headers={"HX-Request": "true"}).text
        assert "shares the hub&#39;s own remotes" in page or "shares the hub's own remotes" in page, action


def test_a_system_excludes_file_is_kept(hub_repo, tmp_path, monkeypatch):
    ignore = tmp_path / "system-ignore"
    ignore.write_text("*.secret\n", encoding="utf-8")
    system = tmp_path / "system.gitconfig"
    system.write_text(f"[core]\n\texcludesFile = {ignore.as_posix()}\n", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(system))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "empty.gitconfig"))
    folder = tmp_path / "Hub Maintenance"
    hub_project.prepare(folder, hub_repo)
    (folder / "key.secret").write_text("x", encoding="utf-8")
    assert git(folder, "check-ignore", "key.secret") == "key.secret"
