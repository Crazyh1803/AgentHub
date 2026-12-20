"""GH3: the GitHub part of the Git panel. A bare repo stands in for GitHub
and a fake stands in for gh; nothing here touches the network."""
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from app import github, gitops
from app.github import Diverged, GitHubError
from app.gitops import GitError, MergeConflict


def git(folder, *args):
    result = subprocess.run(["git", *args], cwd=folder, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def commit(folder, name, text, message="change"):
    (folder / name).parent.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(text, encoding="utf-8")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", message)


@pytest.fixture
def repo(tmp_path, git_identity):
    folder = tmp_path / "proj"
    folder.mkdir()
    git(folder, "init", "-q", "-b", "main")
    commit(folder, "a.txt", "one\n", "first")
    return folder


@pytest.fixture
def hub(tmp_path):
    """The stand-in for GitHub: an empty bare repo."""
    bare = tmp_path / "hub.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    return bare


@pytest.fixture
def linked(repo, hub):
    git(repo, "remote", "add", "origin", str(hub))
    return repo


def other_clone(tmp_path, hub, name="other"):
    """Someone else's copy, to put commits on 'GitHub'."""
    folder = tmp_path / name
    git(tmp_path, "clone", "-q", str(hub), str(folder))
    return folder


# --- URLs, names and secrets --------------------------------------------------

@pytest.mark.parametrize("url", ["https://github.com/you/game.git", "https://github.com/you/game",
                                 "git@github.com:you/game.git", "ssh://git@github.com/you/game.git"])
def test_check_url_takes_https_and_ssh(url):
    assert github.check_url(f"  {url} ") == url


@pytest.mark.parametrize("url", ["", "C:/repos/game", "/srv/game.git", "file:///srv/game.git",
                                 "ext::sh -c touch% /tmp/x", "-uhttps://github.com/a/b",
                                 "https://user:ghp_token@github.com/you/game.git",
                                 "https://github.com/you/game name"])
def test_check_url_refuses_the_rest(url):
    with pytest.raises(GitHubError):
        github.check_url(url)


def test_web_url():
    assert github.web_url("git@github.com:you/game.git") == "https://github.com/you/game"
    assert github.web_url("https://github.com/you/game.git") == "https://github.com/you/game"
    assert github.web_url("https://gitlab.com/you/game.git") is None


def test_repo_names(tmp_path):
    assert github.check_repo_name(" my-game.git ") == "my-game"
    with pytest.raises(GitHubError):
        github.check_repo_name("my game")
    assert github.suggested_name(tmp_path / "My Game!") == "My-Game"


def test_secret_files():
    paths = [".env", "app/.env.local", ".env.example", "client_secret_123.json", "keys/server.pem",
             "id_rsa", "id_rsa.pub", "my.KEY", "src/main.py", "environment.txt"]
    assert github.secret_files(paths) == [".env", "app/.env.local", "client_secret_123.json",
                                          "id_rsa", "keys/server.pem", "my.KEY"]


def test_config_defaults_to_private(tmp_path):
    assert github.config(tmp_path / "missing.yaml") == {"public": False, "owner": ""}
    file = tmp_path / "github.yaml"
    file.write_text("visibility: public\nowner: my-org\n", encoding="utf-8")
    assert github.config(file) == {"public": True, "owner": "my-org"}


# --- link ---------------------------------------------------------------------

def test_link_adds_origin_after_reaching_it(repo, hub, monkeypatch):
    monkeypatch.setattr(github, "check_url", lambda url: url)
    github.link(repo, str(hub))
    assert git(repo, "remote", "get-url", "origin") == str(hub)


def test_link_that_cannot_be_reached_is_undone(repo, tmp_path, monkeypatch):
    monkeypatch.setattr(github, "check_url", lambda url: url)
    with pytest.raises(GitHubError, match="Could not reach"):
        github.link(repo, str(tmp_path / "nowhere.git"))
    assert git(repo, "remote") == ""


def test_link_refuses_a_second_remote(linked):
    with pytest.raises(GitHubError, match="already linked"):
        github.link(linked, "https://github.com/you/game.git")


# --- push ---------------------------------------------------------------------

def test_first_push_sets_upstream_and_state_follows(linked, hub):
    assert github.remote_state(linked)["on_remote"] is False
    assert github.push(linked) == "Pushed main to GitHub."
    assert git(hub, "rev-parse", "main") == git(linked, "rev-parse", "main")
    assert git(linked, "rev-parse", "--abbrev-ref", "main@{upstream}") == "origin/main"
    commit(linked, "b.txt", "two\n")
    state = github.remote_state(linked)
    assert (state["on_remote"], state["ahead"], state["behind"]) == (True, 1, 0)
    github.push(linked)
    assert github.remote_state(linked)["ahead"] == 0


def test_a_git_that_moves_origins_branch_itself_is_no_problem(linked, monkeypatch):
    """git 2.56 does, also for a push to origin's URL (found by CI, RV4)."""
    real = gitops.run

    def run(folder, *args, **kwargs):
        out = real(folder, *args, **kwargs)
        if args[:1] == ("push",):
            real(folder, "update-ref", "refs/remotes/origin/main", "main")
        return out
    monkeypatch.setattr(gitops, "run", run)
    assert github.push(linked) == "Pushed main to GitHub."
    assert git(linked, "rev-parse", "--abbrev-ref", "main@{upstream}") == "origin/main"
    commit(linked, "b.txt", "two\n")
    assert github.push(linked) == "Pushed main to GitHub."


def test_push_refuses_a_tracked_secret(linked, hub):
    commit(linked, ".env", "TOKEN=x\n")
    with pytest.raises(GitHubError, match=r"\.env.*git rm --cached"):
        github.push(linked)
    assert git(hub, "branch") == ""


def test_push_refuses_a_secret_in_an_unpushed_commit_even_if_removed_since(linked, hub):
    commit(linked, "deploy/server.pem", "KEY\n")
    git(linked, "rm", "-q", "--cached", "deploy/server.pem")
    (linked / ".gitignore").write_text("*.pem\n", encoding="utf-8")
    git(linked, "add", ".gitignore")
    git(linked, "commit", "-q", "-m", "untrack")
    with pytest.raises(GitHubError, match="earlier commit in this branch"):
        github.push(linked)
    assert git(hub, "branch") == ""


def test_push_rejected_says_pull_first(linked, hub, tmp_path):
    github.push(linked)
    other = other_clone(tmp_path, hub)
    commit(other, "c.txt", "theirs\n")
    git(other, "push", "-q", "origin", "main")
    commit(linked, "b.txt", "mine\n")
    with pytest.raises(GitHubError, match="Pull first"):
        github.push(linked)


def test_push_needs_a_branch(linked):
    git(linked, "switch", "-q", "--detach")
    with pytest.raises(GitHubError, match="Not on a branch"):
        github.push(linked)


def test_push_without_a_link_is_refused(repo):
    with pytest.raises(GitHubError, match="isn't linked"):
        github.push(repo)


# --- pull and merge GitHub changes --------------------------------------------

def test_pull_fast_forwards(linked, hub, tmp_path):
    github.push(linked)
    other = other_clone(tmp_path, hub)
    commit(other, "c.txt", "theirs\n")
    git(other, "push", "-q", "origin", "main")
    assert github.pull(linked) == "Pulled GitHub's changes into main."
    assert (linked / "c.txt").read_text(encoding="utf-8") == "theirs\n"
    assert "up to date" in github.pull(linked)


def test_pull_keeps_unrelated_local_changes(linked, hub, tmp_path):
    github.push(linked)
    other = other_clone(tmp_path, hub)
    commit(other, "c.txt", "theirs\n")
    git(other, "push", "-q", "origin", "main")
    (linked / "a.txt").write_text("edited\n", encoding="utf-8")
    github.pull(linked)
    assert (linked / "a.txt").read_text(encoding="utf-8") == "edited\n"


def test_pull_never_replaces_an_ignored_file(linked, hub, tmp_path):
    commit(linked, ".gitignore", "local.cfg\n")
    github.push(linked)
    (linked / "local.cfg").write_text("mine\n", encoding="utf-8")
    other = other_clone(tmp_path, hub)
    (other / "local.cfg").write_text("theirs\n", encoding="utf-8")
    git(other, "add", "-f", "local.cfg")
    git(other, "commit", "-q", "-m", "add it anyway")
    git(other, "push", "-q", "origin", "main")
    with pytest.raises(GitError, match="ignored local file"):
        github.pull(linked)
    assert (linked / "local.cfg").read_text(encoding="utf-8") == "mine\n"


def test_pull_of_a_branch_not_on_github(linked):
    with pytest.raises(GitHubError, match="Push it first"):
        github.pull(linked)


def test_diverged_pull_then_merge(linked, hub, tmp_path):
    github.push(linked)
    other = other_clone(tmp_path, hub)
    commit(other, "c.txt", "theirs\n")
    git(other, "push", "-q", "origin", "main")
    commit(linked, "b.txt", "mine\n")
    with pytest.raises(Diverged):
        github.pull(linked)
    state = github.remote_state(linked)
    assert (state["ahead"], state["behind"]) == (1, 1)
    assert "Merged GitHub's changes" in github.merge_remote(linked)
    assert (linked / "c.txt").exists() and (linked / "b.txt").exists()
    github.push(linked)
    assert git(hub, "rev-parse", "main") == git(linked, "rev-parse", "HEAD")


def test_merge_conflict_with_github_is_undone(linked, hub, tmp_path):
    github.push(linked)
    other = other_clone(tmp_path, hub)
    commit(other, "a.txt", "theirs\n")
    git(other, "push", "-q", "origin", "main")
    commit(linked, "a.txt", "mine\n")
    before = git(linked, "rev-parse", "HEAD")
    with pytest.raises(MergeConflict) as caught:
        github.merge_remote(linked)
    assert caught.value.files == ["a.txt"]
    assert git(linked, "rev-parse", "HEAD") == before
    assert git(linked, "status", "--porcelain") == ""


def test_merge_remote_needs_a_clean_tree(linked, hub, tmp_path):
    github.push(linked)
    other = other_clone(tmp_path, hub)
    commit(other, "c.txt", "theirs\n")
    git(other, "push", "-q", "origin", "main")
    commit(linked, "b.txt", "mine\n")
    (linked / "a.txt").write_text("dirty\n", encoding="utf-8")
    with pytest.raises(GitError, match="uncommitted"):
        github.merge_remote(linked)


# --- create (fake gh) ---------------------------------------------------------

@pytest.fixture
def fake_gh(monkeypatch, hub):
    calls = []

    def gh(args, cwd, check=True):
        calls.append(args)
        if args[:2] == ["repo", "create"]:
            git(cwd, "remote", "add", "origin", str(hub))
            return SimpleNamespace(returncode=0, stdout=f"https://github.com/me/{args[2]}\n", stderr="")
        if args[:2] == ["auth", "status"]:
            return SimpleNamespace(returncode=0, stdout="",
                                   stderr="github.com\n  ✓ Logged in to github.com account me (keyring)\n")
        raise AssertionError(args)
    monkeypatch.setattr(github, "_gh", gh)
    monkeypatch.setattr(github.shutil, "which", lambda name, real=shutil.which: "/bin/gh" if name == "gh" else real(name))
    monkeypatch.setattr(github, "config", lambda: {"public": False, "owner": ""})
    return calls


def test_create_makes_a_private_repo_links_and_pushes(repo, hub, fake_gh):
    assert github.create_repo(repo, "my-game") == "https://github.com/me/my-game"
    assert fake_gh[0] == ["repo", "create", "my-game", "--private", "--source", ".", "--remote", "origin"]
    assert git(hub, "rev-parse", "main") == git(repo, "rev-parse", "main")


def test_create_public_under_an_owner(repo, fake_gh, monkeypatch):
    monkeypatch.setattr(github, "config", lambda: {"public": False, "owner": "my-org"})
    github.create_repo(repo, "my-game", public=True)
    assert fake_gh[0][:4] == ["repo", "create", "my-org/my-game", "--public"]


def test_create_refuses_secrets_before_making_anything(repo, fake_gh):
    commit(repo, "client_secret_1.json", "{}\n")
    with pytest.raises(GitHubError, match="client_secret_1.json"):
        github.create_repo(repo, "my-game")
    assert fake_gh == []


def test_create_refuses_when_already_linked(linked, fake_gh):
    with pytest.raises(GitHubError, match="already linked"):
        github.create_repo(linked, "my-game")
    assert fake_gh == []


def test_cli_status_reads_the_account(fake_gh):
    assert github.cli_status() == {"found": True, "signed_in": True, "account": "me", "detail": ""}


def test_cli_status_without_gh(monkeypatch):
    monkeypatch.setattr(github.shutil, "which", lambda name, real=shutil.which: None if name == "gh" else real(name))
    assert github.cli_status()["found"] is False


def test_no_gh_is_a_clear_error(repo, monkeypatch):
    monkeypatch.setattr(github.shutil, "which", lambda name, real=shutil.which: None if name == "gh" else real(name))
    with pytest.raises(GitHubError, match="gh auth login"):
        github.create_repo(repo, "my-game")


def test_push_refuses_a_secret_added_while_resolving_a_merge(linked, hub):
    github.push(linked)
    git(linked, "switch", "-q", "-c", "side")
    commit(linked, "s.txt", "side\n")
    git(linked, "switch", "-q", "main")
    commit(linked, "m.txt", "main\n")
    git(linked, "merge", "-q", "--no-commit", "side")
    (linked / ".env").write_text("TOKEN=x\n", encoding="utf-8")
    git(linked, "add", ".env")
    git(linked, "commit", "-q", "-m", "merge side")
    git(linked, "rm", "-q", "--cached", ".env")
    git(linked, "commit", "-q", "-m", "untrack")
    with pytest.raises(GitHubError, match="earlier commit in this branch"):
        github.push(linked)


def test_stale_remote_copies_do_not_hide_a_secret(linked, hub, tmp_path):
    github.push(linked)
    other = other_clone(tmp_path, hub)
    git(other, "switch", "-q", "-c", "x")
    commit(other, ".env", "TOKEN=x\n")
    git(other, "push", "-q", "origin", "x")
    git(linked, "fetch", "-q", "origin")
    git(other, "push", "-q", "origin", "--delete", "x")     # origin/x is stale here now
    git(linked, "switch", "-q", "-c", "y", "origin/x")
    git(linked, "rm", "-q", "--cached", ".env")
    git(linked, "commit", "-q", "-m", "untrack")
    with pytest.raises(GitHubError, match="earlier commit in this branch"):
        github.push(linked)


def test_push_sends_the_commit_it_checked(linked, hub, monkeypatch):
    checked = git(linked, "rev-parse", "HEAD")
    real = github._refuse_secrets

    def check_then_commit(folder, commit_id, known):
        real(folder, commit_id, known)
        commit(folder, "late.txt", "made after the check\n")
    monkeypatch.setattr(github, "_refuse_secrets", check_then_commit)
    github.push(linked)
    assert git(hub, "rev-parse", "main") == checked
    assert git(linked, "rev-parse", "HEAD") != checked


def test_a_second_push_url_is_refused_before_anything_is_sent(linked, hub, tmp_path):
    github.push(linked)
    before = git(hub, "rev-parse", "main")
    second = tmp_path / "second.git"
    git(tmp_path, "init", "-q", "--bare", str(second))
    git(linked, "remote", "set-url", "--add", "--push", "origin", str(hub))
    git(linked, "remote", "set-url", "--add", "--push", "origin", str(second))
    commit(linked, "b.txt", "two\n")
    with pytest.raises(GitHubError, match="pushes somewhere other"):
        github.push(linked)
    assert git(second, "branch") == ""
    assert git(hub, "rev-parse", "main") == before


def test_a_push_url_added_during_the_check_gets_nothing(linked, hub, tmp_path, monkeypatch):
    second = tmp_path / "second.git"
    git(tmp_path, "init", "-q", "--bare", str(second))
    real = github._refuse_secrets

    def check_then_add(folder, commit_id, known):
        real(folder, commit_id, known)
        git(folder, "remote", "set-url", "--add", "--push", "origin", str(second))
    monkeypatch.setattr(github, "_refuse_secrets", check_then_add)
    github.push(linked)
    assert git(hub, "rev-parse", "main") == git(linked, "rev-parse", "HEAD")
    assert git(second, "branch") == ""
    assert git(linked, "rev-parse", "--abbrev-ref", "main@{upstream}") == "origin/main"


def test_a_push_insteadof_rule_is_refused(linked, hub):
    git(linked, "config", f"url.{hub}-elsewhere.pushInsteadOf", str(hub))
    with pytest.raises(GitHubError, match="pushes somewhere other"):
        github.push(linked)
    assert git(hub, "branch") == ""


def test_a_secret_github_already_has_does_not_block_new_pushes(linked, hub):
    commit(linked, ".env", "TOKEN=x\n")
    git(linked, "push", "-q", "origin", "main")       # on 'GitHub' already, outside the hub
    git(linked, "rm", "-q", "--cached", ".env")
    (linked / ".gitignore").write_text(".env\n", encoding="utf-8")
    git(linked, "add", ".gitignore")
    git(linked, "commit", "-q", "-m", "untrack")
    github.push(linked)
    assert git(hub, "rev-parse", "main") == git(linked, "rev-parse", "HEAD")


def test_github_rewound_after_the_check_is_not_overwritten(linked, hub, tmp_path, monkeypatch):
    github.push(linked)
    older = git(linked, "rev-parse", "HEAD")
    commit(linked, "b.txt", "two\n")
    github.push(linked)
    newer = git(hub, "rev-parse", "main")
    commit(linked, "c.txt", "three\n")
    real = github._refuse_secrets

    def check_then_rewind(folder, commit_id, known):
        real(folder, commit_id, known)
        git(hub, "update-ref", "refs/heads/main", older)  # someone rewinds GitHub meanwhile
    monkeypatch.setattr(github, "_refuse_secrets", check_then_rewind)
    with pytest.raises(GitHubError, match="Pull first"):
        github.push(linked)
    assert git(hub, "rev-parse", "main") == older != newer


def test_push_says_when_the_upstream_could_not_be_set(linked, monkeypatch):
    real = gitops.run

    def run(folder, *args, **kwargs):
        if args[:1] == ("branch",) and args[1].startswith("--set-upstream-to"):
            raise GitError("no such remote-tracking branch")
        return real(folder, *args, **kwargs)
    monkeypatch.setattr(gitops, "run", run)
    message = github.push(linked)
    assert message.startswith("Pushed main to GitHub.") and "no such remote-tracking branch" in message


def test_a_fetch_during_the_push_keeps_its_tracking_value(linked, hub, monkeypatch):
    github.push(linked)
    first = git(linked, "rev-parse", "HEAD")
    commit(linked, "b.txt", "two\n")
    real = gitops.run

    def run(folder, *args, **kwargs):
        out = real(folder, *args, **kwargs)
        if args[:1] == ("push",):
            real(folder, "update-ref", "-d", "refs/remotes/origin/main")  # a pruning fetch meanwhile
        return out
    monkeypatch.setattr(gitops, "run", run)
    message = github.push(linked)
    assert "could not be set" in message
    assert git(linked, "for-each-ref", "refs/remotes/origin/main") == ""
    assert first


def test_gh_is_always_pointed_at_github_com(monkeypatch):
    seen = {}

    def run(cmd, **kwargs):
        seen.update(kwargs["env"])
        return subprocess.CompletedProcess(cmd, 0, "", "")
    monkeypatch.setattr(github.shutil, "which",
                        lambda name, real=shutil.which: "/bin/gh" if name == "gh" else real(name))
    monkeypatch.setattr(github.subprocess, "run", run)
    monkeypatch.setenv("GH_HOST", "github.example.com")     # gh's own setting is overridden
    github._gh(["repo", "view"], cwd=None)
    assert seen["GH_HOST"] == "github.com"
