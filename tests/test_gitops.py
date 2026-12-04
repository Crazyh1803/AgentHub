import subprocess

import pytest

from app import gitops
from app.gitops import GitError


def git(folder, *args):
    result = subprocess.run(["git", *args], cwd=folder, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


@pytest.fixture
def repo(tmp_path, git_identity):
    folder = tmp_path / "proj"
    folder.mkdir()
    git(folder, "init", "-b", "main")
    (folder / "a.txt").write_text("one\n", encoding="utf-8")
    git(folder, "add", "-A")
    git(folder, "commit", "-m", "first")
    return folder


def test_status_shows_branch_changes_and_default(repo):
    git(repo, "branch", "feature/x")
    (repo / "b.txt").write_text("new\n", encoding="utf-8")
    state = gitops.status(repo)
    assert state["branch"] == "main"
    assert state["default"] == "main"
    assert state["changes"] == 1
    assert [b["name"] for b in state["branches"]] == ["main", "feature/x"]
    assert state["branches"][0]["current"] and state["branches"][0]["default"]
    assert state["branches"][1]["merged"]


def test_create_branch_switches_and_keeps_changes(repo):
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    gitops.create_branch(repo, "  feature/menu ")
    assert git(repo, "branch", "--show-current") == "feature/menu"
    assert (repo / "a.txt").read_text(encoding="utf-8") == "two\n"


@pytest.mark.parametrize("name", ["", "-x", "has space", "a..b", "main"])
def test_create_branch_refuses_bad_or_taken_names(repo, name):
    with pytest.raises(GitError):
        gitops.create_branch(repo, name)


def test_switch_refuses_uncommitted_changes(repo):
    git(repo, "branch", "other")
    (repo / "a.txt").write_text("dirty\n", encoding="utf-8")
    with pytest.raises(GitError, match="uncommitted"):
        gitops.switch_branch(repo, "other")
    assert git(repo, "branch", "--show-current") == "main"
    assert (repo / "a.txt").read_text(encoding="utf-8") == "dirty\n"


def test_switch_can_save_changes_first(repo):
    git(repo, "branch", "other")
    (repo / "a.txt").write_text("saved\n", encoding="utf-8")
    gitops.switch_branch(repo, "other", save_first=True)
    assert git(repo, "branch", "--show-current") == "other"
    assert git(repo, "log", "-1", "--format=%s", "main") == "hub: save before switching to other"
    assert git(repo, "show", "main:a.txt") == "saved"


def test_switch_to_missing_branch(repo):
    with pytest.raises(GitError, match="no branch"):
        gitops.switch_branch(repo, "nope")


def test_delete_merged_branch(repo):
    git(repo, "branch", "done")
    gitops.delete_branch(repo, "done")
    assert "done" not in git(repo, "branch")


def test_delete_refuses_current_default_and_unmerged(repo):
    with pytest.raises(GitError, match="checked out"):
        gitops.delete_branch(repo, "main")
    git(repo, "switch", "-c", "work")
    (repo / "a.txt").write_text("work\n", encoding="utf-8")
    git(repo, "commit", "-am", "work")
    with pytest.raises(GitError, match="default"):
        gitops.delete_branch(repo, "main")
    git(repo, "switch", "main")
    with pytest.raises(GitError, match="not fully merged"):
        gitops.delete_branch(repo, "work")
    assert "work" in git(repo, "branch")


def test_detached_head(repo):
    git(repo, "switch", "--detach")
    state = gitops.status(repo)
    assert state["branch"] is None and state["detached_at"]


def test_delete_branch_merged_into_default_while_on_another(repo):
    git(repo, "switch", "-c", "a")
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    git(repo, "commit", "-am", "a")
    git(repo, "switch", "main")
    git(repo, "merge", "--no-ff", "a", "-m", "merge a")
    git(repo, "switch", "-c", "b", "HEAD~1")
    gitops.delete_branch(repo, "a")
    assert "a" not in git(repo, "branch", "--format=%(refname:short)").split()


def test_a_tag_named_like_the_default_branch_does_not_count(repo):
    git(repo, "switch", "-c", "work")
    (repo / "a.txt").write_text("work\n", encoding="utf-8")
    git(repo, "commit", "-am", "work")
    git(repo, "tag", "main", "work")          # tag "main" contains work; branch main does not
    git(repo, "switch", "-c", "other", "refs/heads/main")
    with pytest.raises(GitError, match="not fully merged"):
        gitops.delete_branch(repo, "work")
    assert "work" in git(repo, "for-each-ref", "--format=%(refname)", "refs/heads")
    assert {b["name"] for b in gitops.status(repo)["branches"]} == {"main", "work", "other"}


def test_detached_head_cannot_save_and_does_not_count_as_merged(repo):
    git(repo, "switch", "-c", "work")
    (repo / "a.txt").write_text("work\n", encoding="utf-8")
    git(repo, "commit", "-am", "work")
    git(repo, "switch", "--detach", "work")
    with pytest.raises(GitError, match="not fully merged"):
        gitops.delete_branch(repo, "work")
    (repo / "a.txt").write_text("dirty\n", encoding="utf-8")
    with pytest.raises(GitError, match="Not on a branch"):
        gitops.switch_branch(repo, "main", save_first=True)
    assert (repo / "a.txt").read_text(encoding="utf-8") == "dirty\n"


def test_remote_only_default_falls_back_to_a_local_branch(repo, tmp_path):
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", "-b", "trunk", str(remote))
    git(repo, "push", str(remote), "main:trunk")
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "fetch", "origin")
    git(repo, "remote", "set-head", "origin", "trunk")
    state = gitops.status(repo)
    assert state["default"] == "main"


def test_a_refused_save_leaves_the_index_as_it_was(repo):
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    git(repo, "branch", "other")
    (repo / "staged.txt").write_text("s\n", encoding="utf-8")
    git(repo, "add", "staged.txt")
    (repo / "a.txt").write_text("unstaged\n", encoding="utf-8")
    with pytest.raises(GitError):
        gitops.switch_branch(repo, "other", save_first=True)
    assert git(repo, "diff", "--cached", "--name-only") == "staged.txt"
    assert git(repo, "diff", "--name-only") == "a.txt"
    assert git(repo, "branch", "--show-current") == "main"


def test_merged_into_the_checked_out_branch_counts(repo):
    git(repo, "switch", "-c", "work")
    (repo / "a.txt").write_text("work\n", encoding="utf-8")
    git(repo, "commit", "-am", "work")
    git(repo, "switch", "-c", "big")          # contains work; main does not
    git(repo, "branch", "-f", "small", "work")
    by_name = {b["name"]: b for b in gitops.status(repo)["branches"]}
    assert by_name["small"]["merged"] and by_name["work"]["merged"]
    gitops.delete_branch(repo, "small")
