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
    gitops.switch_branch(repo, "other", save_first=True, expected_from="main")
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
    with pytest.raises(GitError, match="nothing was saved"):
        gitops.switch_branch(repo, "main", save_first=True, expected_from="work")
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
        gitops.switch_branch(repo, "other", save_first=True, expected_from="main")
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


def test_a_folder_inside_another_repo_is_refused(repo):
    inner = repo / "inner"
    inner.mkdir()
    (inner / "f.txt").write_text("f", encoding="utf-8")
    with pytest.raises(GitError, match="not the top"):
        gitops.status(inner)
    with pytest.raises(GitError, match="not the top"):
        gitops.create_branch(inner, "x")
    assert "x" not in git(repo, "branch")


def test_a_branch_name_with_a_non_breaking_space(repo):
    name = "fix" + chr(0xA0) + "menu"
    gitops.create_branch(repo, name)
    assert gitops.status(repo)["branch"] == name
    gitops.switch_branch(repo, "main")
    assert name in [b["name"] for b in gitops.status(repo)["branches"]]
    gitops.delete_branch(repo, name)
    assert [b["name"] for b in gitops.status(repo)["branches"]] == ["main"]


def test_a_branch_moved_after_the_check_is_kept(repo, monkeypatch):
    git(repo, "branch", "work")
    checked = gitops._container

    def merged_then_moved(*args):
        result = checked(*args)
        git(repo, "switch", "-q", "work")
        (repo / "late.txt").write_text("late", encoding="utf-8")
        git(repo, "add", "late.txt")
        git(repo, "commit", "-qm", "late")
        git(repo, "switch", "-q", "main")
        return result
    monkeypatch.setattr(gitops, "_container", merged_then_moved)
    with pytest.raises(GitError, match="changed while"):
        gitops.delete_branch(repo, "work")
    assert git(repo, "log", "-1", "--format=%s", "work") == "late"


def test_a_refused_save_keeps_intent_to_add(repo):
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh" + chr(10) + "exit 1" + chr(10), encoding="utf-8")
    git(repo, "branch", "other")
    (repo / "new.txt").write_text("n", encoding="utf-8")
    git(repo, "add", "-N", "new.txt")
    before = (repo / ".git" / "index").read_bytes()
    with pytest.raises(GitError):
        gitops.switch_branch(repo, "other", save_first=True, expected_from="main")
    assert (repo / ".git" / "index").read_bytes() == before


def test_no_save_during_an_unfinished_merge(repo):
    git(repo, "switch", "-c", "a")
    (repo / "a.txt").write_text("from a" + chr(10), encoding="utf-8")
    git(repo, "commit", "-qam", "a")
    git(repo, "switch", "main")
    (repo / "a.txt").write_text("from main" + chr(10), encoding="utf-8")
    git(repo, "commit", "-qam", "main")
    subprocess.run(["git", "merge", "a"], cwd=repo, capture_output=True)   # conflicts
    with pytest.raises(GitError, match="merge is not finished"):
        gitops.switch_branch(repo, "a", save_first=True, expected_from="main")
    assert git(repo, "ls-files", "--unmerged")     # still unresolved, nothing committed


def test_untracked_files_count_even_when_the_repo_hides_them(repo):
    git(repo, "config", "status.showUntrackedFiles", "no")
    git(repo, "branch", "other")
    (repo / "dir").mkdir()
    (repo / "dir" / "one.txt").write_text("1", encoding="utf-8")
    (repo / "dir" / "two.txt").write_text("2", encoding="utf-8")
    assert gitops.status(repo)["changes"] == 2
    with pytest.raises(GitError, match="uncommitted"):
        gitops.switch_branch(repo, "other")


def test_a_rename_counts_once(repo):
    git(repo, "mv", "a.txt", "b.txt")
    assert gitops.status(repo)["changes"] == 1


def test_switch_never_replaces_an_ignored_file(repo):
    git(repo, "switch", "-qc", "tracks-env")
    (repo / ".env").write_text("from branch", encoding="utf-8")
    git(repo, "add", ".env")
    git(repo, "commit", "-qm", "env")
    git(repo, "switch", "-q", "main")
    (repo / ".gitignore").write_text(".env" + chr(10), encoding="utf-8")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-qm", "ignore")
    (repo / ".env").write_text("my secret", encoding="utf-8")
    with pytest.raises(GitError):
        gitops.switch_branch(repo, "tracks-env")
    assert (repo / ".env").read_text(encoding="utf-8") == "my secret"


def test_a_stale_confirm_saves_nothing(repo):
    git(repo, "branch", "other")
    git(repo, "switch", "-qc", "moved")
    (repo / "a.txt").write_text("dirty", encoding="utf-8")
    with pytest.raises(GitError, match="changed to 'moved'"):
        gitops.switch_branch(repo, "other", save_first=True, expected_from="main")
    assert git(repo, "log", "-1", "--format=%s") == "first"


def test_nothing_else_can_stage_while_the_hub_saves(repo):
    """The save holds git's index.lock through the commit: a program that
    tries to stage meanwhile (here a hook, outside the private index) is
    refused instead of having its staging dropped afterwards."""
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh" + chr(10)
                    + "env -u GIT_INDEX_FILE git add other.txt 2> err.txt; echo $? > rc.txt" + chr(10)
                    + "exit 0" + chr(10), encoding="utf-8")
    git(repo, "branch", "elsewhere")
    (repo / "a.txt").write_text("changed", encoding="utf-8")
    gitops.switch_branch(repo, "elsewhere", save_first=True, expected_from="main")
    assert (repo / "rc.txt").read_text(encoding="utf-8").strip() != "0"
    assert "index.lock" in (repo / "err.txt").read_text(encoding="utf-8")
    assert not (repo / ".git" / "index.lock").exists()
    assert git(repo, "show", "main:a.txt") == "changed"
    assert git(repo, "diff", "--cached", "--name-only") == ""


def test_a_save_waits_for_no_one_holding_the_lock(repo):
    git(repo, "branch", "other")
    (repo / ".git" / "index.lock").write_text("", encoding="utf-8")
    (repo / "a.txt").write_text("changed", encoding="utf-8")
    with pytest.raises(GitError, match="index.lock exists"):
        gitops.switch_branch(repo, "other", save_first=True, expected_from="main")
    assert (repo / ".git" / "index.lock").exists()     # someone else's: left alone


def _merged_branch_with_a_worktree(repo, tmp_path):
    """Branch `side` is merged into main and checked out in a linked worktree."""
    git(repo, "branch", "side")
    other = tmp_path / "other-tree"
    git(repo, "worktree", "add", "-q", str(other), "side")
    return other


def test_a_branch_checked_out_in_another_worktree_is_kept(repo, tmp_path):
    _merged_branch_with_a_worktree(repo, tmp_path)
    with pytest.raises(GitError, match="checked out in another worktree"):
        gitops.delete_branch(repo, "side")
    assert "side" in gitops._branches(repo)


def test_a_branch_being_rebased_in_another_worktree_is_kept(repo, tmp_path):
    other = _merged_branch_with_a_worktree(repo, tmp_path)
    # A rebase that stops part way (its --exec step fails): the worktree is
    # then on a detached HEAD, but the rebase still needs the branch.
    subprocess.run(["git", "rebase", "--exec", "false", "--root"], cwd=other, capture_output=True)
    assert "detached" in git(repo, "worktree", "list")
    with pytest.raises(GitError, match="being rebased"):
        gitops.delete_branch(repo, "side")
    assert "side" in gitops._branches(repo)


def test_a_branch_being_bisected_in_another_worktree_is_kept(repo, tmp_path):
    other = _merged_branch_with_a_worktree(repo, tmp_path)
    git(other, "bisect", "start")
    git(other, "bisect", "bad", "HEAD")
    git(other, "switch", "-q", "--detach", "HEAD")
    with pytest.raises(GitError, match="being bisected"):
        gitops.delete_branch(repo, "side")


def test_an_alias_branch_is_not_deleted_and_its_target_stays(repo):
    git(repo, "branch", "other")
    git(repo, "symbolic-ref", "refs/heads/alias", "refs/heads/other")
    with pytest.raises(GitError, match="another name for refs/heads/other"):
        gitops.delete_branch(repo, "alias")
    assert {"main", "other", "alias"} <= set(gitops._branches(repo))


def test_the_delete_is_kept_if_the_containing_branch_moves(repo, monkeypatch):
    """`work` is merged into main; main is reset back before the delete
    runs, so main no longer holds work's commit: the transaction refuses."""
    git(repo, "switch", "-qc", "work")
    (repo / "a.txt").write_text("work", encoding="utf-8")
    git(repo, "commit", "-qam", "work")
    git(repo, "switch", "-q", "main")
    git(repo, "merge", "-q", "--ff-only", "work")
    git(repo, "switch", "-qc", "parked", "HEAD~1")
    checked = gitops._in_use

    def checked_then_main_moved(*args):
        result = checked(*args)
        git(repo, "update-ref", "refs/heads/main", "refs/heads/main~1")
        return result
    monkeypatch.setattr(gitops, "_in_use", checked_then_main_moved)
    with pytest.raises(GitError, match="changed while it was being deleted"):
        gitops.delete_branch(repo, "work")
    assert "work" in gitops._branches(repo)


def test_a_checkout_before_the_lock_saves_nothing(repo, monkeypatch):
    git(repo, "branch", "other")
    git(repo, "branch", "third")
    (repo / "a.txt").write_text("dirty", encoding="utf-8")
    counted = gitops._changes

    def counted_then_checkout(folder):
        result = counted(folder)
        git(repo, "switch", "-q", "third")      # a terminal, just before the lock
        return result
    monkeypatch.setattr(gitops, "_changes", counted_then_checkout)
    with pytest.raises(GitError, match="changed to 'third'"):
        gitops.switch_branch(repo, "other", save_first=True, expected_from="main")
    assert git(repo, "log", "-1", "--format=%s", "third") == "first"
    assert not (repo / ".git" / "index.lock").exists()


def test_a_save_needs_the_confirmed_branch(repo):
    git(repo, "branch", "other")
    (repo / "a.txt").write_text("dirty", encoding="utf-8")
    with pytest.raises(GitError, match="which branch"):
        gitops.switch_branch(repo, "other", save_first=True)


def test_checked_out_in_a_reftable_worktree_is_kept(tmp_path, git_identity):
    folder = tmp_path / "rt"
    folder.mkdir()
    made = subprocess.run(["git", "init", "-q", "-b", "main", "--ref-format=reftable"],
                          cwd=folder, capture_output=True, text=True)
    if made.returncode != 0:
        if "unknown option" in made.stderr and "ref-format" in made.stderr:
            pytest.skip("this git has no reftable support (git 2.45+)")
        pytest.fail(made.stderr)
    (folder / "a.txt").write_text("a", encoding="utf-8")
    git(folder, "add", "-A")
    git(folder, "commit", "-qm", "first")
    git(folder, "branch", "side")
    git(folder, "worktree", "add", "-q", str(tmp_path / "rt-side"), "side")
    with pytest.raises(GitError, match="checked out in another worktree"):
        gitops.delete_branch(folder, "side")


def test_an_unfinished_cherry_pick_sequence_blocks_a_save(repo):
    git(repo, "switch", "-qc", "picks")
    for text in ("pick1", "pick2"):
        (repo / "a.txt").write_text(text + chr(10), encoding="utf-8")
        git(repo, "commit", "-qam", text)
    git(repo, "switch", "-q", "main")
    (repo / "a.txt").write_text("main" + chr(10), encoding="utf-8")
    git(repo, "commit", "-qam", "main")
    subprocess.run(["git", "cherry-pick", "picks~1", "picks"], cwd=repo, capture_output=True)
    (repo / "a.txt").write_text("resolved" + chr(10), encoding="utf-8")
    git(repo, "add", "a.txt")
    git(repo, "commit", "-qm", "resolved by hand")      # CHERRY_PICK_HEAD is gone now
    (repo / "b.txt").write_text("b", encoding="utf-8")
    with pytest.raises(GitError, match="sequence is not finished"):
        gitops.switch_branch(repo, "picks", save_first=True, expected_from="main")


def test_deleting_a_branch_drops_its_settings(repo):
    git(repo, "branch", "done")
    git(repo, "config", "branch.done.remote", "origin")
    git(repo, "config", "branch.done.merge", "refs/heads/done")
    gitops.delete_branch(repo, "done")
    assert subprocess.run(["git", "config", "branch.done.remote"], cwd=repo,
                          capture_output=True).returncode != 0


def test_a_commit_whose_post_commit_hook_runs_long_still_updates_the_index(repo, monkeypatch):
    monkeypatch.setattr(gitops, "TIMEOUT_S", 3)
    hook = repo / ".git" / "hooks" / "post-commit"
    hook.write_text("#!/bin/sh" + chr(10) + "sleep 6" + chr(10), encoding="utf-8")
    hook.chmod(0o755)
    git(repo, "branch", "other")
    (repo / "a.txt").write_text("saved", encoding="utf-8")
    with pytest.raises(GitError, match="committed, but git then reported"):
        gitops.switch_branch(repo, "other", save_first=True, expected_from="main")
    hook.unlink()
    assert git(repo, "log", "-1", "--format=%s", "main") == "hub: save before switching to other"
    assert git(repo, "status", "--porcelain") == ""          # the index follows the commit
    assert not (repo / ".git" / "index.lock").exists()


def test_a_failed_commit_never_publishes_the_private_index_when_head_moved(repo):
    """A pre-commit hook (standing in for another program) moves HEAD and
    then refuses: the save must not take that as its own commit."""
    git(repo, "commit", "-q", "--allow-empty", "-m", "elsewhere")
    other_commit = git(repo, "rev-parse", "HEAD")
    git(repo, "update-ref", "refs/heads/main", "HEAD~1")
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh" + chr(10) + f"git update-ref refs/heads/main {other_commit}" + chr(10)
                    + "exit 1" + chr(10), encoding="utf-8")
    hook.chmod(0o755)
    git(repo, "branch", "other")
    (repo / "staged.txt").write_text("s", encoding="utf-8")
    git(repo, "add", "staged.txt")
    (repo / "a.txt").write_text("unstaged", encoding="utf-8")
    before = (repo / ".git" / "index").read_bytes()
    with pytest.raises(GitError) as refused:
        gitops.switch_branch(repo, "other", save_first=True, expected_from="main")
    assert "committed" not in str(refused.value)
    assert (repo / ".git" / "index").read_bytes() == before


def test_a_branch_whose_settings_cannot_be_removed_says_so(repo):
    git(repo, "branch", "done")
    git(repo, "config", "branch.done.remote", "origin")
    (repo / ".git" / "config.lock").write_text("", encoding="utf-8")
    try:
        with pytest.raises(GitError, match="could not be"):
            gitops.delete_branch(repo, "done")
    finally:
        (repo / ".git" / "config.lock").unlink()
    assert "done" not in gitops._branches(repo)


def test_a_look_alike_commit_from_a_hook_is_not_taken_as_the_save(repo):
    """Same parent, same subject, different content: still not this save."""
    message = "hub: save before switching to other"
    hook = repo / ".git" / "hooks" / "pre-commit"
    hook.write_text("#!/bin/sh" + chr(10)
                    + "tree=$(GIT_INDEX_FILE= git write-tree)" + chr(10)
                    + f"c=$(git commit-tree $tree -p HEAD -m '{message}')" + chr(10)
                    + "git update-ref refs/heads/main $c" + chr(10)
                    + "exit 1" + chr(10), encoding="utf-8")
    hook.chmod(0o755)
    git(repo, "branch", "other")
    (repo / "a.txt").write_text("mine", encoding="utf-8")
    before = (repo / ".git" / "index").read_bytes()
    with pytest.raises(GitError) as refused:
        gitops.switch_branch(repo, "other", save_first=True, expected_from="main")
    assert "committed" not in str(refused.value)
    assert (repo / ".git" / "index").read_bytes() == before
    assert git(repo, "log", "-1", "--format=%s", "main") == message     # the look-alike landed


def test_a_rewritten_message_and_a_slow_post_commit_hook_still_count(repo, monkeypatch):
    monkeypatch.setattr(gitops, "TIMEOUT_S", 3)
    hooks = repo / ".git" / "hooks"
    (hooks / "commit-msg").write_text("#!/bin/sh" + chr(10) + 'echo "reworded" > "$1"' + chr(10),
                                      encoding="utf-8")
    (hooks / "post-commit").write_text("#!/bin/sh" + chr(10) + "sleep 6" + chr(10), encoding="utf-8")
    for hook in ("commit-msg", "post-commit"):
        (hooks / hook).chmod(0o755)
    git(repo, "branch", "other")
    (repo / "a.txt").write_text("saved", encoding="utf-8")
    with pytest.raises(GitError, match="committed, but git then reported"):
        gitops.switch_branch(repo, "other", save_first=True, expected_from="main")
    (hooks / "post-commit").unlink()
    assert git(repo, "log", "-1", "--format=%s", "main") == "reworded"
    assert git(repo, "status", "--porcelain") == ""


def test_a_branch_without_settings_deletes_cleanly_in_any_language(repo, monkeypatch):
    monkeypatch.setenv("LANGUAGE", "de")
    git(repo, "branch", "done")
    gitops.delete_branch(repo, "done")
    assert "done" not in gitops._branches(repo)


def test_a_post_commit_hook_that_stages_then_times_out_still_counts(repo, monkeypatch):
    monkeypatch.setattr(gitops, "TIMEOUT_S", 3)
    hook = repo / ".git" / "hooks" / "post-commit"
    hook.write_text("#!/bin/sh" + chr(10) + "echo extra > extra.txt; git add extra.txt" + chr(10)
                    + "sleep 6" + chr(10), encoding="utf-8")
    hook.chmod(0o755)
    git(repo, "branch", "other")
    (repo / "a.txt").write_text("saved", encoding="utf-8")
    with pytest.raises(GitError, match="committed, but git then reported"):
        gitops.switch_branch(repo, "other", save_first=True, expected_from="main")
    hook.unlink()
    assert git(repo, "log", "-1", "--format=%s", "main") == "hub: save before switching to other"
    # the index follows the commit: nothing staged reverts the save
    assert "a.txt" not in git(repo, "diff", "--cached", "--name-only").split()


def test_settings_of_a_longer_branch_name_are_not_mistaken(repo):
    git(repo, "branch", "done")
    git(repo, "branch", "done.extra")
    git(repo, "config", "branch.done.extra.remote", "origin")
    gitops.delete_branch(repo, "done")
    assert git(repo, "config", "branch.done.extra.remote") == "origin"


def test_a_settings_lookup_failure_says_the_branch_was_deleted(repo, monkeypatch):
    git(repo, "branch", "done")
    real = gitops._run

    def config_fails(folder, *args, **kwargs):
        if args[:2] == ("config", "--local"):
            raise GitError("config unreadable")
        return real(folder, *args, **kwargs)
    monkeypatch.setattr(gitops, "_run", config_fails)
    with pytest.raises(GitError, match="was deleted, but its settings"):
        gitops.delete_branch(repo, "done")
