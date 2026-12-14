"""M4b: Merge into the hub merges only tested code, only when asked."""

import json
import subprocess
from contextlib import closing

import pytest
from conftest import FakeAgent
from test_hub_project import hub_client, hub_repo, run_in  # noqa: F401 (fixtures)

from app import main
from app.db import connect


def git(folder, *args):
    return subprocess.run(["git", *args], cwd=folder, capture_output=True, text=True).stdout.strip()


def hub_folder(settings):
    return settings.projects_root / "Hub Maintenance"


def uid(settings):
    with closing(connect(settings.db_path)) as conn:
        return conn.execute("SELECT uid FROM projects WHERE type = 'hub'").fetchone()[0]


def mark_tested(settings, commit, passed=True):
    results = settings.db_path.parent / "hub-tests"
    results.mkdir(parents=True, exist_ok=True)
    (results / f"{commit}.json").write_text(json.dumps(
        {"commit": commit, "passed": passed, "summary": "9 passed" if passed else "1 failed", "tail": ""}),
        encoding="utf-8")


def panel(client, settings):
    return client.get(f"/projects/{uid(settings)}/hub-merge").text


def post(client, settings, path="", data=None, htmx=True):
    headers = {"HX-Request": "true"} if htmx else {}
    return client.post(f"/projects/{uid(settings)}/hub-merge{path}", data=data or {}, headers=headers)


def confirm(hub_repo, commit):
    """What the panel's button sends: the commit, the running branch and its tip."""
    return {"commit": commit, "target": git(hub_repo, "symbolic-ref", "--short", "HEAD") or "main",
            "tip": git(hub_repo, "rev-parse", "HEAD")}


def shown(hub_repo):
    """What the Bring in button sends: the running branch and its tip."""
    return {"target": git(hub_repo, "symbolic-ref", "--short", "HEAD"), "tip": git(hub_repo, "rev-parse", "HEAD")}


def agent_commit(settings):
    with closing(connect(settings.db_path)) as conn:
        run_in(conn, settings, FakeAgent())         # adds src/hello.txt on hub/maintenance
    return git(hub_folder(settings), "rev-parse", "HEAD")


def test_nothing_to_merge_at_first(hub_client, settings):
    page = panel(hub_client, settings)
    assert "Nothing to merge" in page and "Merge into the hub</button>" not in page


def test_untested_or_failed_work_cannot_be_merged(hub_client, settings, hub_repo):
    commit = agent_commit(settings)
    assert "isn&#39;t tested yet" in panel(hub_client, settings)
    assert "isn&#39;t tested yet" in post(hub_client, settings, data=confirm(hub_repo, commit)).text
    mark_tested(settings, commit, passed=False)
    assert "tests failed" in post(hub_client, settings, data=confirm(hub_repo, commit)).text
    assert "hello.txt" not in git(hub_repo, "ls-tree", "-r", "--name-only", "main")


def test_tested_work_merges_into_the_running_branch_exactly_as_tested(hub_client, settings, hub_repo):
    commit = agent_commit(settings)
    mark_tested(settings, commit)
    page = panel(hub_client, settings)
    assert "Merge into the hub</button>" in page and "hx-confirm" in page and "9 passed" in page
    before = git(hub_repo, "rev-parse", "main")
    answer = post(hub_client, settings, data=confirm(hub_repo, commit)).text
    assert "Merged hub/maintenance" in answer and "restarts" in answer
    assert git(hub_repo, "rev-parse", "main^1") == before and git(hub_repo, "rev-parse", "main^2") == commit
    assert git(hub_repo, "rev-parse", "main^{tree}") == git(hub_repo, "rev-parse", f"{commit}^{{tree}}")
    assert "Nothing to merge" in answer


def test_a_merge_needs_the_panels_button_the_commit_shown_and_a_quiet_hub(hub_client, settings, hub_repo,
                                                                          monkeypatch):
    commit = agent_commit(settings)
    mark_tested(settings, commit)
    assert post(hub_client, settings, data=confirm(hub_repo, commit), htmx=False).status_code == 403
    assert "isn&#39;t a commit" in post(hub_client, settings, data=confirm(hub_repo, "main")).text
    assert "isn&#39;t on hub/maintenance" in post(hub_client, settings, data=confirm(hub_repo, "0" * 40)).text
    with monkeypatch.context() as patched:
        patched.setattr(main, "_hub_working", lambda: True)
        assert "Something is running" in post(hub_client, settings, data=confirm(hub_repo, commit)).text
    old = git(hub_repo, "rev-parse", "main")
    (hub_folder(settings) / "src" / "more.txt").write_text("x", encoding="utf-8")
    git(hub_folder(settings), "add", "src/more.txt")
    git(hub_folder(settings), "commit", "-m", "more")
    mark_tested(settings, git(hub_folder(settings), "rev-parse", "HEAD"))
    assert "moved on" in post(hub_client, settings, data=confirm(hub_repo, commit)).text
    assert git(hub_repo, "rev-parse", "main") == old


def test_a_running_branch_that_moved_on_must_be_brought_in_and_tested_first(hub_client, settings, hub_repo):
    commit = agent_commit(settings)
    mark_tested(settings, commit)
    (hub_repo / "src" / "dan.txt").write_text("Dan's own change\n", encoding="utf-8")
    git(hub_repo, "add", "-A")
    git(hub_repo, "commit", "-m", "Dan's change on main")
    page = panel(hub_client, settings)
    assert "has commits hub/maintenance doesn" in page and "Bring in main</button>" in page
    assert "Merge into the hub</button>" not in page
    answer = post(hub_client, settings, "/bring-in", data=shown(hub_repo)).text
    assert "Brought main into hub/maintenance" in answer and "tested yet" in answer
    assert (hub_folder(settings) / "src" / "dan.txt").is_file()
    assert git(hub_folder(settings), "status", "--porcelain") == ""
    new = git(hub_folder(settings), "rev-parse", "HEAD")
    mark_tested(settings, new)
    assert "Merged" in post(hub_client, settings, data=confirm(hub_repo, new)).text


def test_a_conflict_bringing_in_is_undone(hub_client, settings, hub_repo):
    (hub_folder(settings) / "src" / "app.py").write_text("print('maintenance')\n", encoding="utf-8")
    git(hub_folder(settings), "commit", "-am", "maintenance edit")
    (hub_repo / "src" / "app.py").write_text("print('dan')\n", encoding="utf-8")
    git(hub_repo, "commit", "-am", "dan edit")
    answer = post(hub_client, settings, "/bring-in", data=shown(hub_repo)).text
    assert "couldn&#39;t bring in main" in answer
    assert git(hub_folder(settings), "status", "--porcelain") == ""
    assert (hub_folder(settings) / "src" / "app.py").read_text(encoding="utf-8") == "print('maintenance')\n"


def test_a_merge_git_refuses_in_the_running_checkout_changes_nothing(hub_client, settings, hub_repo):
    commit = agent_commit(settings)
    mark_tested(settings, commit)
    (hub_repo / "src" / "hello.txt").write_text("Dan's untracked file\n", encoding="utf-8")
    old = git(hub_repo, "rev-parse", "main")
    answer = post(hub_client, settings, data=confirm(hub_repo, commit)).text
    assert "git refused the merge" in answer and "nothing changed" in answer
    assert git(hub_repo, "rev-parse", "main") == old
    assert (hub_repo / "src" / "hello.txt").read_text(encoding="utf-8") == "Dan's untracked file\n"
    assert subprocess.run(["git", "rev-parse", "-q", "--verify", "MERGE_HEAD"], cwd=hub_repo).returncode != 0


def test_a_detached_running_hub_has_nothing_to_merge_into(hub_client, settings, hub_repo):
    git(hub_repo, "switch", "--detach", "main")
    assert "isn&#39;t on a branch" in panel(hub_client, settings)


def test_only_hub_maintenance_has_the_panel(hub_client, settings):
    from app.projects import create_project, load_types
    from app.settings import ROOT
    with closing(connect(settings.db_path)) as conn:
        create_project(conn, settings.projects_root, load_types(ROOT / "types")["utility"], "Tool")
        other = conn.execute("SELECT uid FROM projects WHERE name = 'Tool'").fetchone()[0]
    assert hub_client.get(f"/projects/{other}/hub-merge").status_code == 404
    assert "/hub-merge" not in hub_client.get(f"/projects/{other}").text
    assert "/hub-merge" in hub_client.get(f"/projects/{uid(settings)}").text


def test_the_merge_goes_only_to_the_branch_and_tip_that_were_confirmed(hub_client, settings, hub_repo):
    commit = agent_commit(settings)
    mark_tested(settings, commit)
    shown = confirm(hub_repo, commit)
    (hub_repo / "src" / "cli.txt").write_text("committed from a terminal\n", encoding="utf-8")
    git(hub_repo, "add", "-A")
    git(hub_repo, "commit", "-m", "a terminal commit after the page was drawn")
    moved = git(hub_repo, "rev-parse", "main")
    assert "has moved" in post(hub_client, settings, data=shown).text
    git(hub_repo, "switch", "-c", "other")
    assert "has moved" in post(hub_client, settings, data={**confirm(hub_repo, commit), "target": "main"}).text
    assert git(hub_repo, "rev-parse", "main") == moved and git(hub_repo, "rev-parse", "other") == moved


def test_an_ignored_file_in_the_way_is_never_overwritten(hub_client, settings, hub_repo):
    commit = agent_commit(settings)
    mark_tested(settings, commit)
    ignore = hub_repo.parent / "dan-ignore"
    ignore.write_text("src/hello.txt\n", encoding="utf-8")
    git(hub_repo, "config", "--worktree", "core.excludesFile", str(ignore))
    (hub_repo / "src" / "hello.txt").write_text("Dan's ignored file\n", encoding="utf-8")
    old = git(hub_repo, "rev-parse", "main")
    answer = post(hub_client, settings, data=confirm(hub_repo, commit)).text
    assert "git refused the merge" in answer and "nothing changed" in answer
    assert git(hub_repo, "rev-parse", "main") == old
    assert (hub_repo / "src" / "hello.txt").read_text(encoding="utf-8") == "Dan's ignored file\n"


def test_bring_in_never_throws_away_a_merge_already_in_progress(hub_client, settings, hub_repo):
    folder = hub_folder(settings)
    (folder / "src" / "app.py").write_text("print('maintenance')\n", encoding="utf-8")
    git(folder, "commit", "-am", "maintenance edit")
    (hub_repo / "src" / "app.py").write_text("print('dan')\n", encoding="utf-8")
    git(hub_repo, "commit", "-am", "dan edit")
    git(folder, "merge", "main")                                    # conflicts; resolved by hand, not committed
    (folder / "src" / "app.py").write_text("print('resolved')\n", encoding="utf-8")
    answer = post(hub_client, settings, "/bring-in", data=shown(hub_repo)).text
    assert "in the middle of a merge" in answer
    assert subprocess.run(["git", "rev-parse", "-q", "--verify", "MERGE_HEAD"], cwd=folder).returncode == 0
    assert (folder / "src" / "app.py").read_text(encoding="utf-8") == "print('resolved')\n"


def test_no_merge_while_the_hubs_tests_are_reserved(hub_client, settings, hub_repo):
    from app import hub_tests
    commit = agent_commit(settings)
    mark_tested(settings, commit)
    assert hub_tests.reserve()
    try:
        assert "Something is running" in post(hub_client, settings, data=confirm(hub_repo, commit)).text
    finally:
        hub_tests.release()
    assert "Merged" in post(hub_client, settings, data=confirm(hub_repo, commit)).text


def test_bring_in_takes_only_the_branch_and_tip_that_were_confirmed(hub_client, settings, hub_repo):
    agent_commit(settings)
    (hub_repo / "src" / "dan.txt").write_text("one\n", encoding="utf-8")
    git(hub_repo, "add", "-A")
    git(hub_repo, "commit", "-m", "Dan one")
    seen = shown(hub_repo)
    (hub_repo / "src" / "dan.txt").write_text("two\n", encoding="utf-8")
    git(hub_repo, "commit", "-am", "Dan two, after the page was drawn")
    before = git(hub_folder(settings), "rev-parse", "HEAD")
    assert "has moved" in post(hub_client, settings, "/bring-in", data=seen).text
    assert git(hub_folder(settings), "rev-parse", "HEAD") == before


def test_a_failed_bring_in_leaves_someone_elses_merge_alone(hub_client, settings, hub_repo, monkeypatch):
    from app import hub_merge
    folder = hub_folder(settings)
    (folder / "src" / "app.py").write_text("print('maintenance')\n", encoding="utf-8")
    git(folder, "commit", "-am", "maintenance edit")
    (hub_repo / "src" / "app.py").write_text("print('dan')\n", encoding="utf-8")
    git(hub_repo, "commit", "-am", "dan edit")
    other = git(hub_repo, "commit-tree", "HEAD^{tree}", "-p", "HEAD^", "-m", "someone else's work")
    git(hub_repo, "branch", "other-work", other)            # same change, another commit
    real_run = hub_merge._run

    def racing(where, *args):
        if args[:1] == ("merge",) and "--no-edit" in args:       # another git starts its merge first
            real_run(where, "merge", "other-work")
            (where / "src" / "app.py").write_text("print('their resolution')\n", encoding="utf-8")
        return real_run(where, *args)

    monkeypatch.setattr(hub_merge, "_run", racing)
    answer = post(hub_client, settings, "/bring-in", data=shown(hub_repo)).text
    assert "left alone" in answer
    assert (folder / "src" / "app.py").read_text(encoding="utf-8") == "print('their resolution')\n"


def test_a_tag_named_like_the_branch_changes_nothing(hub_client, settings, hub_repo):
    git(hub_repo, "tag", "main", "HEAD")
    page = hub_client.get(f"/projects/{uid(settings)}/hub-merge").text
    assert "<code>main</code>" in page and "Nothing to merge" in page


def _after_read_tree(monkeypatch, then):
    """Run `then(root)` right after the merge updates the files, once."""
    from app import hub_merge
    real_run = hub_merge._run
    done = []

    def racing(where, *args):
        result = real_run(where, *args)
        if args[:1] == ("read-tree",) and not done:
            done.append(1)
            then(where)
        return result

    monkeypatch.setattr(hub_merge, "_run", racing)


def test_a_switch_during_the_merge_moves_no_branch_and_puts_the_files_back(hub_client, settings, hub_repo,
                                                                             monkeypatch):
    commit = agent_commit(settings)
    mark_tested(settings, commit)
    data = confirm(hub_repo, commit)
    git(hub_repo, "branch", "other")
    _after_read_tree(monkeypatch, lambda root: git(root, "symbolic-ref", "HEAD", "refs/heads/other"))
    answer = post(hub_client, settings, data=data).text
    assert "left main during the merge" in answer and "put back" in answer
    assert git(hub_repo, "rev-parse", "main") == data["tip"] == git(hub_repo, "rev-parse", "other")
    assert not (hub_repo / "src" / "hello.txt").exists()


def test_a_branch_moved_during_the_merge_is_left_where_it_went(hub_client, settings, hub_repo, monkeypatch):
    commit = agent_commit(settings)
    mark_tested(settings, commit)
    data = confirm(hub_repo, commit)
    elsewhere = git(hub_repo, "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", "moved meanwhile")
    _after_read_tree(monkeypatch, lambda root: git(root, "update-ref", "refs/heads/main", elsewhere))
    answer = post(hub_client, settings, data=data).text
    assert "main moved during the merge" in answer and "put back" in answer
    assert git(hub_repo, "rev-parse", "main") == elsewhere
    assert not (hub_repo / "src" / "hello.txt").exists()


def test_a_merge_leaves_a_clean_checkout_on_the_branch(hub_client, settings, hub_repo):
    commit = agent_commit(settings)
    mark_tested(settings, commit)
    assert "Merged" in post(hub_client, settings, data=confirm(hub_repo, commit)).text
    assert git(hub_repo, "symbolic-ref", "HEAD") == "refs/heads/main"
    assert git(hub_repo, "status", "--porcelain") == ""
    assert (hub_repo / "src" / "hello.txt").is_file()
    assert "merge hub/maintenance into main" in git(hub_repo, "reflog", "-1", "main")


def test_the_panel_says_tests_are_running_and_reloads_itself_meanwhile(hub_client, settings, hub_repo):
    from app import hub_tests
    commit = agent_commit(settings)
    assert "delay:15s" not in panel(hub_client, settings)
    assert hub_tests.reserve(commit)
    try:
        page = panel(hub_client, settings)
        assert f"Hub tests running</strong> on <code>{commit[:7]}" in page and "load delay:15s" in page
    finally:
        hub_tests.release()
    assert "Hub tests running" not in panel(hub_client, settings)
