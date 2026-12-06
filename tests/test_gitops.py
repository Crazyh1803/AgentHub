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


def test_a_branch_without_settings_deletes_cleanly_in_any_language(repo, monkeypatch):
    monkeypatch.setenv("LANGUAGE", "de")
    git(repo, "branch", "done")
    gitops.delete_branch(repo, "done")
    assert "done" not in gitops._branches(repo)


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


def _during_commit_tree(monkeypatch, action):
    """Run `action()` just before the save's commit-tree: another program
    acting while the hub holds the index lock."""
    real = gitops._run

    def run(folder, *args, **kwargs):
        if args and args[0] == "commit-tree":
            action()
        return real(folder, *args, **kwargs)
    monkeypatch.setattr(gitops, "_run", run)


def test_a_branch_moved_during_the_save_saves_nothing_and_keeps_the_index(repo, monkeypatch):
    git(repo, "commit", "-q", "--allow-empty", "-m", "elsewhere")
    elsewhere = git(repo, "rev-parse", "HEAD")
    git(repo, "update-ref", "refs/heads/main", "HEAD~1")
    git(repo, "branch", "other")
    (repo / "staged.txt").write_text("s", encoding="utf-8")
    git(repo, "add", "staged.txt")
    (repo / "new.txt").write_text("n", encoding="utf-8")
    git(repo, "add", "-N", "new.txt")                       # intent-to-add kept too
    (repo / "a.txt").write_text("unstaged", encoding="utf-8")
    before = (repo / ".git" / "index").read_bytes()
    _during_commit_tree(monkeypatch, lambda: git(repo, "update-ref", "refs/heads/main", elsewhere))
    with pytest.raises(GitError, match="moved while the hub was saving"):
        gitops.switch_branch(repo, "other", save_first=True, expected_from="main")
    assert (repo / ".git" / "index").read_bytes() == before
    assert git(repo, "rev-parse", "main") == elsewhere      # the other program's move stands
    assert not (repo / ".git" / "index.lock").exists()


def test_nothing_else_can_stage_while_the_hub_saves(repo, monkeypatch):
    git(repo, "branch", "elsewhere")
    (repo / "a.txt").write_text("changed", encoding="utf-8")
    (repo / "other.txt").write_text("o", encoding="utf-8")
    attempts = []
    _during_commit_tree(monkeypatch, lambda: attempts.append(subprocess.run(
        ["git", "add", "other.txt"], cwd=repo, capture_output=True, text=True)))
    gitops.switch_branch(repo, "elsewhere", save_first=True, expected_from="main")
    assert attempts[0].returncode != 0 and "index.lock" in attempts[0].stderr
    assert git(repo, "show", "main:a.txt") == "changed"
    assert git(repo, "diff", "--cached", "--name-only") == ""
    assert not (repo / ".git" / "index.lock").exists()


def test_the_save_runs_no_commit_hooks(repo):
    hooks = repo / ".git" / "hooks"
    (hooks / "pre-commit").write_text("#!/bin/sh" + chr(10) + "exit 1" + chr(10), encoding="utf-8")
    (hooks / "post-commit").write_text("#!/bin/sh" + chr(10) + "touch ran.txt" + chr(10),
                                       encoding="utf-8")
    for hook in ("pre-commit", "post-commit"):
        (hooks / hook).chmod(0o755)
    git(repo, "branch", "other")
    (repo / "a.txt").write_text("saved", encoding="utf-8")
    gitops.switch_branch(repo, "other", save_first=True, expected_from="main")
    assert git(repo, "log", "-1", "--format=%s", "main") == "hub: save before switching to other"
    assert git(repo, "show", "main:a.txt") == "saved"
    assert not (repo / "ran.txt").exists()
    assert git(repo, "status", "--porcelain") == ""


def test_a_ref_move_reported_as_failed_after_it_happened_still_counts(repo, monkeypatch):
    """E.g. a reference-transaction hook timing out after the ref moved:
    update-ref errors, but the branch is on the hub's exact commit."""
    real = gitops._run

    def run(folder, *args, **kwargs):
        result = real(folder, *args, **kwargs)
        if args and args[0] == "update-ref" and "-m" in args:
            raise GitError("git update-ref took over 60 seconds and was stopped.")
        return result
    monkeypatch.setattr(gitops, "_run", run)
    git(repo, "branch", "other")
    (repo / "a.txt").write_text("saved", encoding="utf-8")
    gitops.switch_branch(repo, "other", save_first=True, expected_from="main")
    assert git(repo, "show", "main:a.txt") == "saved"
    assert git(repo, "branch", "--show-current") == "other"
    assert git(repo, "status", "--porcelain") == ""


def test_a_save_is_signed_when_the_repo_signs_commits(repo, monkeypatch):
    git(repo, "config", "commit.gpgSign", "true")
    git(repo, "branch", "other")
    (repo / "a.txt").write_text("saved", encoding="utf-8")
    seen = []
    real = gitops._run

    def run(folder, *args, **kwargs):
        if args and args[0] == "commit-tree":
            seen.append(args)
            args = tuple(a for a in args if a != "-S")      # no key in tests
        return real(folder, *args, **kwargs)
    monkeypatch.setattr(gitops, "_run", run)
    gitops.switch_branch(repo, "other", save_first=True, expected_from="main")
    assert "-S" in seen[0]


def test_changes_only_inside_a_submodule_are_not_an_empty_save(repo, tmp_path):
    sub_source = tmp_path / "sub-src"
    sub_source.mkdir()
    git(sub_source, "init", "-q", "-b", "main")
    (sub_source / "s.txt").write_text("s", encoding="utf-8")
    git(sub_source, "add", "-A")
    git(sub_source, "commit", "-qm", "sub")
    git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub_source), "sub")
    git(repo, "commit", "-qm", "add sub")
    git(repo, "branch", "other")
    (repo / "sub" / "s.txt").write_text("changed in the submodule", encoding="utf-8")
    with pytest.raises(GitError, match="inside a submodule"):
        gitops.switch_branch(repo, "other", save_first=True, expected_from="main")
    assert git(repo, "branch", "--show-current") == "main"
    assert git(repo, "log", "-1", "--format=%s") == "add sub"


def test_a_malformed_signing_setting_is_an_error_not_an_unsigned_save(repo):
    git(repo, "config", "commit.gpgSign", "maybe")
    git(repo, "branch", "other")
    (repo / "a.txt").write_text("saved", encoding="utf-8")
    with pytest.raises(GitError, match="bad boolean|invalid|maybe"):
        gitops.switch_branch(repo, "other", save_first=True, expected_from="main")
    assert git(repo, "log", "-1", "--format=%s") == "first"
    assert not (repo / ".git" / "index.lock").exists()


def test_an_unverifiable_ref_move_says_so(repo, monkeypatch):
    real = gitops._run

    def run(folder, *args, **kwargs):
        if args and args[0] == "update-ref" and "-m" in args:
            raise GitError("update-ref stopped")
        if args[:2] == ("rev-parse", "--verify") and args[2] == "refs/heads/main":
            raise GitError("can't read refs")
        return real(folder, *args, **kwargs)
    monkeypatch.setattr(gitops, "_run", run)
    git(repo, "branch", "other")
    (repo / "a.txt").write_text("saved", encoding="utf-8")
    with pytest.raises(GitError, match="could not check whether it moved"):
        gitops.switch_branch(repo, "other", save_first=True, expected_from="main")


# --- GH2: merge into main ---------------------------------------------------

def _branch_with_commit(repo, name, path="b.txt", text="from branch"):
    git(repo, "switch", "-qc", name)
    (repo / path).write_text(text, encoding="utf-8")
    git(repo, "add", path)
    git(repo, "commit", "-qm", f"work on {name}")
    git(repo, "switch", "-q", "main")


def test_merge_makes_one_merge_commit_and_stays_on_main(repo):
    _branch_with_commit(repo, "feature")
    git(repo, "switch", "-q", "feature")
    assert gitops.merge_into_default(repo, "feature") == "main"
    assert git(repo, "branch", "--show-current") == "main"
    assert git(repo, "log", "-1", "--format=%s") == "hub: merge feature into main"
    assert git(repo, "rev-list", "--parents", "-1", "HEAD").count(" ") == 2   # a real merge commit
    assert (repo / "b.txt").read_text(encoding="utf-8") == "from branch"


def test_a_conflict_is_undone_lists_files_and_switches_back(repo):
    _branch_with_commit(repo, "feature", "a.txt", "feature side")
    (repo / "a.txt").write_text("main side", encoding="utf-8")
    git(repo, "commit", "-qam", "main side")
    main_tip = git(repo, "rev-parse", "main")
    git(repo, "switch", "-q", "feature")
    with pytest.raises(gitops.MergeConflict) as conflict:
        gitops.merge_into_default(repo, "feature")
    assert conflict.value.files == ["a.txt"]
    assert git(repo, "branch", "--show-current") == "feature"
    assert git(repo, "rev-parse", "main") == main_tip
    assert git(repo, "status", "--porcelain") == ""
    assert not (repo / ".git" / "MERGE_HEAD").exists()


def test_merge_refuses_uncommitted_changes(repo):
    _branch_with_commit(repo, "feature")
    (repo / "a.txt").write_text("dirty", encoding="utf-8")
    with pytest.raises(GitError, match="uncommitted"):
        gitops.merge_into_default(repo, "feature")
    assert (repo / "a.txt").read_text(encoding="utf-8") == "dirty"


@pytest.mark.parametrize("name, message", [("main", "default branch"), ("nope", "no branch")])
def test_merge_refuses_the_default_and_missing_branches(repo, name, message):
    with pytest.raises(GitError, match=message):
        gitops.merge_into_default(repo, name)


def test_merge_of_an_already_merged_branch_does_nothing(repo):
    git(repo, "branch", "same")
    with pytest.raises(GitError, match="already merged"):
        gitops.merge_into_default(repo, "same")
    assert git(repo, "log", "-1", "--format=%s") == "first"


def test_a_refused_merge_is_undone(repo):
    _branch_with_commit(repo, "feature")
    hook = repo / ".git" / "hooks" / "pre-merge-commit"
    hook.write_text("#!/bin/sh" + chr(10) + "exit 1" + chr(10), encoding="utf-8")
    hook.chmod(0o755)
    git(repo, "switch", "-q", "feature")
    with pytest.raises(GitError, match="stopped and was undone"):
        gitops.merge_into_default(repo, "feature")
    assert git(repo, "branch", "--show-current") == "feature"
    assert git(repo, "log", "-1", "--format=%s", "main") == "first"
    assert git(repo, "status", "--porcelain") == ""


def test_merge_never_overwrites_an_ignored_file(repo):
    (repo / ".gitignore").write_text(".env" + chr(10), encoding="utf-8")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-qm", "ignore .env")
    git(repo, "switch", "-qc", "adds-env")
    (repo / ".env").write_text("tracked", encoding="utf-8")
    git(repo, "add", "-f", ".env")
    git(repo, "commit", "-qm", "track env")
    git(repo, "switch", "-q", "main")
    (repo / ".env").write_text("my secret", encoding="utf-8")
    with pytest.raises(GitError, match="would replace ignored local file"):
        gitops.merge_into_default(repo, "adds-env")
    assert (repo / ".env").read_text(encoding="utf-8") == "my secret"
    assert git(repo, "log", "-1", "--format=%s") == "ignore .env"


def test_a_merge_that_cannot_be_undone_says_so(repo, monkeypatch):
    _branch_with_commit(repo, "feature", "a.txt", "feature side")
    (repo / "a.txt").write_text("main side", encoding="utf-8")
    git(repo, "commit", "-qam", "main side")
    real = gitops._try
    monkeypatch.setattr(gitops, "_try", lambda folder, *args, **kw:
                        None if args[:2] == ("merge", "--abort") else real(folder, *args, **kw))
    with pytest.raises(GitError, match="could not undo it"):
        gitops.merge_into_default(repo, "feature")


def test_a_merge_that_landed_before_an_error_is_reported_as_merged(repo, monkeypatch):
    _branch_with_commit(repo, "feature")
    real = gitops._run

    def run(folder, *args, **kwargs):
        result = real(folder, *args, **kwargs)
        if args and args[0] == "merge" and "--no-ff" in args:
            raise GitError("git merge took over 60 seconds and was stopped.")
        return result
    monkeypatch.setattr(gitops, "_run", run)
    with pytest.raises(GitError, match="was merged into main, but"):
        gitops.merge_into_default(repo, "feature")
    assert git(repo, "log", "-1", "--format=%s") == "hub: merge feature into main"


def test_a_failed_merge_from_a_detached_head_goes_back_there(repo):
    _branch_with_commit(repo, "feature", "a.txt", "feature side")
    (repo / "a.txt").write_text("main side", encoding="utf-8")
    git(repo, "commit", "-qam", "main side")
    git(repo, "switch", "-q", "--detach", "HEAD~1")
    where = git(repo, "rev-parse", "HEAD")
    with pytest.raises(gitops.MergeConflict):
        gitops.merge_into_default(repo, "feature")
    assert git(repo, "branch", "--show-current") == ""
    assert git(repo, "rev-parse", "HEAD") == where


def test_merge_never_removes_an_ignored_folder_an_incoming_file_replaces(repo):
    (repo / ".gitignore").write_text("local/" + chr(10), encoding="utf-8")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-qm", "ignore local/")
    git(repo, "switch", "-qc", "adds-file")
    (repo / "local").write_text("a file now", encoding="utf-8")
    git(repo, "add", "-f", "local")
    git(repo, "commit", "-qm", "local is a file")
    git(repo, "switch", "-q", "main")
    (repo / "local").mkdir()
    (repo / "local" / "secret").write_text("keep me", encoding="utf-8")
    with pytest.raises(GitError, match="local/secret"):
        gitops.merge_into_default(repo, "adds-file")
    assert (repo / "local" / "secret").read_text(encoding="utf-8") == "keep me"


def test_an_ignored_file_made_by_a_checkout_hook_still_blocks_and_goes_back(repo):
    (repo / ".gitignore").write_text(".env" + chr(10), encoding="utf-8")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-qm", "ignore .env")
    git(repo, "switch", "-qc", "adds-env")
    (repo / ".env").write_text("tracked", encoding="utf-8")
    git(repo, "add", "-f", ".env")
    git(repo, "commit", "-qm", "track env")
    git(repo, "switch", "-qc", "work", "main")
    hook = repo / ".git" / "hooks" / "post-checkout"
    hook.write_text("#!/bin/sh" + chr(10) + "[ -f .env ] || echo made-by-hook > .env" + chr(10),
                    encoding="utf-8")
    hook.chmod(0o755)
    with pytest.raises(GitError, match="ignored local file"):
        gitops.merge_into_default(repo, "adds-env")
    assert (repo / ".env").read_text(encoding="utf-8").strip() == "made-by-hook"
    assert git(repo, "branch", "--show-current") == "work"


def test_a_merge_stopped_before_merge_head_is_undone(repo, monkeypatch):
    _branch_with_commit(repo, "feature")
    real = gitops._run

    def run(folder, *args, **kwargs):
        if args and args[0] == "merge" and "--no-ff" in args:
            real(folder, "merge", "--no-commit", "--no-ff", args[-1])     # stages the result
            (folder / ".git" / "MERGE_HEAD").unlink()                     # as if cut off before it
            (folder / ".git" / "MERGE_MSG").unlink(missing_ok=True)
            (folder / ".git" / "MERGE_MODE").unlink(missing_ok=True)
            raise GitError("git merge took over 60 seconds and was stopped.")
        return real(folder, *args, **kwargs)
    monkeypatch.setattr(gitops, "_run", run)
    git(repo, "switch", "-qc", "work")
    with pytest.raises(GitError, match="stopped and was undone"):
        gitops.merge_into_default(repo, "feature")
    assert git(repo, "branch", "--show-current") == "work"
    assert git(repo, "status", "--porcelain") == ""
    assert not (repo / "b.txt").exists()


def test_a_path_deleted_on_both_sides_and_recreated_ignored_does_not_block(repo):
    (repo / "old.txt").write_text("old", encoding="utf-8")
    git(repo, "add", "old.txt")
    git(repo, "commit", "-qm", "old")
    git(repo, "switch", "-qc", "feature")
    git(repo, "rm", "-q", "old.txt")
    (repo / "b.txt").write_text("b", encoding="utf-8")
    git(repo, "add", "b.txt")
    git(repo, "commit", "-qm", "feature drops old")
    git(repo, "switch", "-q", "main")
    git(repo, "rm", "-q", "old.txt")
    (repo / ".gitignore").write_text("old.txt" + chr(10), encoding="utf-8")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-qm", "main drops old, ignores it")
    (repo / "old.txt").write_text("local", encoding="utf-8")
    gitops.merge_into_default(repo, "feature")
    assert (repo / "old.txt").read_text(encoding="utf-8") == "local"


def test_files_a_checkout_hook_changes_are_never_merged_or_reset(repo):
    _branch_with_commit(repo, "feature")
    git(repo, "switch", "-qc", "work")
    hook = repo / ".git" / "hooks" / "post-checkout"
    hook.write_text("#!/bin/sh" + chr(10)
                    + '[ "$(git branch --show-current)" = main ] && { echo hook-edit > a.txt; git add a.txt; }'
                    + chr(10) + "exit 0" + chr(10), encoding="utf-8")
    hook.chmod(0o755)
    with pytest.raises(GitError, match="changed files"):
        gitops.merge_into_default(repo, "feature")
    hook.unlink()
    assert git(repo, "branch", "--show-current") == "work"
    assert (repo / "a.txt").read_text(encoding="utf-8").strip() == "hook-edit"
    assert git(repo, "diff", "--cached", "--name-only") == "a.txt"
    assert git(repo, "log", "-1", "--format=%s", "main") == "first"


def test_a_failed_switch_back_is_reported(repo, monkeypatch):
    (repo / ".gitignore").write_text(".env" + chr(10), encoding="utf-8")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-qm", "ignore .env")
    git(repo, "switch", "-qc", "adds-env")
    (repo / ".env").write_text("tracked", encoding="utf-8")
    git(repo, "add", "-f", ".env")
    git(repo, "commit", "-qm", "track env")
    git(repo, "switch", "-qc", "work", "main")
    hook = repo / ".git" / "hooks" / "post-checkout"
    hook.write_text("#!/bin/sh" + chr(10) + "[ -f .env ] || echo made-by-hook > .env" + chr(10),
                    encoding="utf-8")
    hook.chmod(0o755)
    monkeypatch.setattr(gitops, "_go_back", lambda *args: False)
    with pytest.raises(GitError, match="could not go back to work; you are on main"):
        gitops.merge_into_default(repo, "adds-env")


def test_a_switch_back_that_worked_despite_a_failing_hook_counts(repo):
    git(repo, "switch", "-qc", "work")
    hook = repo / ".git" / "hooks" / "post-checkout"
    hook.write_text("#!/bin/sh" + chr(10) + "exit 1" + chr(10), encoding="utf-8")
    hook.chmod(0o755)
    switched = subprocess.run(["git", "switch", "-q", "main"], cwd=repo, capture_output=True)
    assert switched.returncode != 0 and git(repo, "branch", "--show-current") == "main"
    assert gitops._go_back(repo, "work", git(repo, "rev-parse", "work"))
    assert git(repo, "branch", "--show-current") == "work"


def test_a_failing_hook_on_the_first_checkout_goes_back(repo):
    _branch_with_commit(repo, "feature")
    git(repo, "switch", "-qc", "work")
    hook = repo / ".git" / "hooks" / "post-checkout"
    hook.write_text("#!/bin/sh" + chr(10)
                    + '[ "$(git branch --show-current)" = main ] && exit 1' + chr(10)
                    + "exit 0" + chr(10), encoding="utf-8")
    hook.chmod(0o755)
    with pytest.raises(GitError):
        gitops.merge_into_default(repo, "feature")
    assert git(repo, "branch", "--show-current") == "work"
    assert git(repo, "log", "-1", "--format=%s", "main") == "first"


def test_no_switch_back_when_the_first_switch_never_moved(repo, monkeypatch):
    _branch_with_commit(repo, "feature")
    git(repo, "switch", "-qc", "work")
    calls = []
    real = gitops._run

    def run(folder, *args, **kwargs):
        if args and args[0] == "switch":
            calls.append(args)
            if args[-1] == "main":
                raise GitError("refused before moving")
        return real(folder, *args, **kwargs)
    monkeypatch.setattr(gitops, "_run", run)
    with pytest.raises(GitError, match="refused before moving"):
        gitops.merge_into_default(repo, "feature")
    assert calls == [("switch", "--no-overwrite-ignore", "main")]       # no second switch
    assert git(repo, "branch", "--show-current") == "work"


def test_status_on_an_unborn_branch(repo):
    git(repo, "branch", "feature")
    git(repo, "switch", "-q", "--orphan", "fresh")
    state = gitops.status(repo)
    assert state["branch"] == "fresh"
    by_name = {b["name"]: b for b in state["branches"]}
    assert by_name["main"]["in_default"] and by_name["feature"]["in_default"]


def test_in_default_marks_only_work_main_has(repo):
    git(repo, "switch", "-qc", "work")
    (repo / "w.txt").write_text("w", encoding="utf-8")
    git(repo, "add", "w.txt")
    git(repo, "commit", "-qm", "w")
    git(repo, "branch", "small")
    by_name = {b["name"]: b for b in gitops.status(repo)["branches"]}
    assert by_name["main"]["in_default"]
    assert not by_name["work"]["in_default"] and not by_name["small"]["in_default"]
    assert by_name["small"]["merged"]            # in the checked-out branch, so deletable


def test_a_git_failure_looking_up_the_branch_is_not_hidden(repo, monkeypatch):
    real = gitops._run

    def run(folder, *args, **kwargs):
        if args[:1] == ("for-each-ref",) and args[-1] == "refs/heads/main":
            raise GitError("git for-each-ref took over 60 seconds and was stopped.")
        return real(folder, *args, **kwargs)
    monkeypatch.setattr(gitops, "_run", run)
    with pytest.raises(GitError, match="took over"):
        gitops._contained_in(repo, "main")


def test_merged_state_uses_the_commit_found_even_if_the_branch_is_renamed(repo, monkeypatch):
    git(repo, "branch", "feature/x")
    real = gitops._run

    def run(folder, *args, **kwargs):
        out = real(folder, *args, **kwargs)
        if args[:1] == ("for-each-ref",) and args[-1] == "refs/heads/main":
            real(folder, "branch", "-m", "main", "trunk")
        return out
    monkeypatch.setattr(gitops, "_run", run)
    assert "feature/x" in gitops._contained_in(repo, "main")
    assert git(repo, "branch", "--list", "main").strip() == ""


def test_a_git_failure_reading_merged_state_is_not_hidden(repo, monkeypatch):
    real = gitops._run

    def run(folder, *args, **kwargs):
        if args[:1] == ("for-each-ref",) and any(a.startswith("--merged=") for a in args):
            raise GitError("git for-each-ref took over 60 seconds and was stopped.")
        return real(folder, *args, **kwargs)
    monkeypatch.setattr(gitops, "_run", run)
    with pytest.raises(GitError, match="took over"):
        gitops.status(repo)
