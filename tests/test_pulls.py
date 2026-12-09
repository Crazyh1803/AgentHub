"""GH5: pull requests. A bare repo stands in for GitHub and a fake for gh."""
import json
import subprocess
import urllib.parse
from types import SimpleNamespace

import pytest

from app import github, pulls
from app.github import GitHubError
from app.gitops import GitError
from conftest import link


def git(folder, *args):
    result = subprocess.run(["git", *args], cwd=folder, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def commit(folder, name, text, message="change"):
    (folder / name).write_text(text, encoding="utf-8")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", message)


@pytest.fixture
def hub(tmp_path):
    bare = tmp_path / "hub.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    return bare


@pytest.fixture
def repo(tmp_path, hub, git_identity, monkeypatch):
    folder = tmp_path / "proj"
    folder.mkdir()
    git(folder, "init", "-q", "-b", "main")
    commit(folder, "a.txt", "one\n", "first")
    git(folder, "remote", "add", "origin", str(hub))
    git(folder, "push", "-q", "-u", "origin", "main")
    git(folder, "switch", "-q", "-c", "feature/main-menu")
    commit(folder, "b.txt", "two\n", "hub: run 7 - Add the main menu")
    commit(folder, "c.txt", "three\n", "a hand-made commit")
    commit(folder, "d.txt", "four\n", "hub: run 9 - Fix the menu colours")
    monkeypatch.setattr(pulls, "repo_slug", lambda folder: "me/game")
    return folder


class FakeGh:
    def __init__(self):
        self.calls = []
        self.prs = []
        self.default = "main"
        self.slug = "me/game"
        self.api_error = None

    def __call__(self, args, cwd, check=True):
        self.calls.append(args)
        if args[0] == "api":                     # open pull requests by owner:branch
            assert args[:4] == ["api", "--hostname", "github.com", "--paginate"]
            assert args[-2:] == ["--jq", ".[].head.repo.node_id"]
            args = ["api", "--paginate", *args[4:]]
            query = urllib.parse.parse_qs(args[2].split("?", 1)[1])
            owner, branch = query["head"][0].split(":", 1)
            assert owner == self.slug.split("/")[0] and query["state"] == ["open"]
            assert args[2].startswith(f"repos/{self.slug}/")
            if self.api_error:
                raise GitHubError(self.api_error)
            repos = ["R_fork" if pr["isCrossRepository"] else "R_game" for pr in self.prs
                     if pr["state"] == "OPEN" and pr["headRefName"] == branch]
            return SimpleNamespace(returncode=0, stdout=chr(10).join(repos), stderr="")
        if args[:2] == ["repo", "view"]:
            info = {"id": "R_game", "nameWithOwner": self.slug,
                    "defaultBranchRef": {"name": self.default}}
            return SimpleNamespace(returncode=0, stdout=json.dumps(info), stderr="")
        if args[:2] == ["pr", "view"]:
            found = [pr for pr in self.prs if pr["number"] == int(args[2])]
            assert found, args
            return SimpleNamespace(returncode=0, stdout=json.dumps(found[0]), stderr="")
        if args[:2] == ["pr", "create"]:
            return SimpleNamespace(returncode=0, stdout="https://github.com/me/game/pull/3\n", stderr="")
        if args[:2] == ["pr", "list"]:
            state = args[args.index("--state") + 1]
            prs = [pr for pr in self.prs if state == "all" or pr["state"].lower() == state]
            if "--head" in args:
                prs = [pr for pr in prs if pr["headRefName"] == args[args.index("--head") + 1]]
            return SimpleNamespace(returncode=0, stdout=json.dumps(prs), stderr="")
        raise AssertionError(args)


@pytest.fixture
def gh(monkeypatch):
    fake = FakeGh()
    monkeypatch.setattr(github, "_gh", fake)
    return fake


def merged_pr(branch, oid, cross=False):
    return {"number": 3, "title": "Main menu", "url": "https://github.com/me/game/pull/3",
            "state": "MERGED", "headRefName": branch, "baseRefName": "main",
            "headRefOid": oid, "isCrossRepository": cross}


def test_title_and_body(repo):
    assert pulls.title_for("feature/main-menu") == "Main menu"
    assert pulls.title_for("fix_colours") == "Fix colours"
    body = pulls.body_for(repo, "feature/main-menu", "main")
    assert "- Run 7: Add the main menu" in body and "- Run 9: Fix the menu colours" in body
    assert "hand-made" not in body
    assert body.index("Run 7") < body.index("Run 9")


def test_open_pr_needs_the_branch_pushed_as_it_is(repo, gh):
    with pytest.raises(GitHubError, match="isn't on GitHub yet"):
        pulls.open_pr(repo, "feature/main-menu")
    git(repo, "push", "-q", "origin", "feature/main-menu")
    commit(repo, "e.txt", "five\n")
    with pytest.raises(GitHubError, match="isn't the same as yours"):
        pulls.open_pr(repo, "feature/main-menu")
    assert [call for call in gh.calls if call[0] == "pr"] == []


def test_open_pr(repo, gh):
    git(repo, "push", "-q", "origin", "feature/main-menu")
    assert pulls.open_pr(repo, "feature/main-menu") == "https://github.com/me/game/pull/3"
    args = gh.calls[-1]
    assert args[:4] == ["pr", "create", "--repo", "me/game"]
    assert args[args.index("--base") + 1] == "main"
    assert args[args.index("--head") + 1] == "feature/main-menu"
    assert args[args.index("--title") + 1] == "Main menu"
    assert "Run 7" in args[args.index("--body") + 1]


def test_open_pr_refuses_the_default_and_unknown_branches(repo, gh):
    with pytest.raises(GitHubError, match="default branch"):
        pulls.open_pr(repo, "main")
    with pytest.raises(GitHubError, match="no branch named"):
        pulls.open_pr(repo, "nope")


def test_list_marks_what_can_be_deleted(repo, gh, hub):
    git(repo, "push", "-q", "origin", "feature/main-menu")
    tip = git(repo, "rev-parse", "HEAD")
    gh.prs = [merged_pr("feature/main-menu", tip),
              dict(merged_pr("gone", "0" * 40), number=2),
              dict(merged_pr("feature/other", tip), number=1, state="OPEN")]
    listed = {pr["number"]: pr for pr in pulls.list_prs(repo)}
    assert listed[3]["can_delete"] is True
    assert listed[2]["can_delete"] is False          # branch no longer on GitHub
    assert listed[1]["can_delete"] is False          # not merged


def test_list_does_not_offer_a_branch_that_moved_after_the_merge(repo, gh):
    git(repo, "push", "-q", "origin", "feature/main-menu")
    gh.prs = [merged_pr("feature/main-menu", git(repo, "rev-parse", "HEAD"))]
    commit(repo, "e.txt", "five\n")
    git(repo, "push", "-q", "origin", "feature/main-menu")
    assert pulls.list_prs(repo)[0]["can_delete"] is False


def test_delete_remote_branch_after_merge(repo, gh, hub):
    git(repo, "push", "-q", "origin", "feature/main-menu")
    gh.prs = [merged_pr("feature/main-menu", git(repo, "rev-parse", "HEAD"))]
    pulls.delete_remote_branch(repo, "feature/main-menu", 3, git(repo, "rev-parse", "HEAD"))
    assert "feature/main-menu" not in git(hub, "branch")
    assert "feature/main-menu" in git(repo, "branch")                     # local stays
    assert git(repo, "for-each-ref", "refs/remotes/origin/feature/main-menu") == ""


def test_delete_refused_without_a_merged_pr_at_that_commit(repo, gh, hub):
    git(repo, "push", "-q", "origin", "feature/main-menu")
    old = git(repo, "rev-parse", "HEAD~1")
    tip = git(repo, "rev-parse", "HEAD")
    gh.prs = [merged_pr("feature/main-menu", old)]
    with pytest.raises(GitHubError, match="isn't a merged one"):
        pulls.delete_remote_branch(repo, "feature/main-menu", 3, tip)
    gh.prs = [merged_pr("feature/main-menu", tip, cross=True)]
    with pytest.raises(GitHubError, match="isn't a merged one"):
        pulls.delete_remote_branch(repo, "feature/main-menu", 3, tip)
    assert "feature/main-menu" in git(hub, "branch")


def test_delete_refuses_the_default_branch(repo, gh):
    with pytest.raises(GitHubError, match="never deleted"):
        pulls.delete_remote_branch(repo, "main", 1, "0" * 40)


def test_delete_is_leased_on_the_commit_checked(repo, gh, hub, tmp_path, monkeypatch):
    git(repo, "push", "-q", "origin", "feature/main-menu")
    tip = git(repo, "rev-parse", "HEAD")
    gh.prs = [merged_pr("feature/main-menu", tip)]
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", "-b", "feature/main-menu", str(hub), str(other))
    real = github._gh

    def gh_then_push(args, cwd, check=True):
        out = real(args, cwd, check)
        if args[0] == "api":        # the last lookup before the push
            commit(other, "late.txt", "late\n")
            git(other, "push", "-q", "origin", "feature/main-menu")    # someone pushes meanwhile
        return out
    monkeypatch.setattr(github, "_gh", gh_then_push)
    with pytest.raises(GitHubError, match="was not deleted"):
        pulls.delete_remote_branch(repo, "feature/main-menu", 3, tip)
    assert "feature/main-menu" in git(hub, "branch")


def test_repo_slug_needs_github(tmp_path, git_identity):
    folder = tmp_path / "plain"
    folder.mkdir()
    git(folder, "init", "-q")
    git(folder, "remote", "add", "origin", "https://gitlab.com/me/game.git")
    with pytest.raises(GitHubError, match="github.com"):
        pulls.repo_slug(folder)
    git(folder, "remote", "set-url", "origin", "git@github.com:me/game.git")
    assert pulls.repo_slug(folder) == "me/game"


def test_bad_gh_output_is_a_clear_error():
    with pytest.raises(GitHubError, match="couldn't read"):
        pulls._parse("not json")


# --- the panel ------------------------------------------------------------------

HTMX = {"HX-Request": "true"}


def test_panel_loads_pull_requests_only_for_a_github_repo(client, settings):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    folder = settings.projects_root / "MyGame"
    assert 'id="pulls"' not in client.get("/projects/1/git").text
    git(folder, "remote", "add", "origin", "https://github.com/me/game.git")
    assert f'hx-get="{link(1)}/git/prs"' in client.get("/projects/1/git").text


def test_pulls_section_lists_and_offers_open(client, settings, gh, monkeypatch):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    folder = settings.projects_root / "MyGame"
    git(folder, "branch", "feature/x")
    monkeypatch.setattr(pulls, "repo_slug", lambda folder: "me/game")
    monkeypatch.setattr(pulls, "_remote_heads", lambda folder: {})
    gh.prs = [dict(merged_pr("feature/old", "1" * 40), state="OPEN")]
    page = client.get("/projects/1/git/prs").text
    assert 'href="https://github.com/me/game/pull/3"' in page and "Main menu" in page
    assert '<option value="feature/x"' in page and "Delete branch on GitHub" not in page


def test_pulls_section_shows_a_gh_error(client, settings, monkeypatch):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    page = client.get("/projects/1/git/prs").text
    assert 'class="error"' in page and "github.com repo" in page


def test_pull_request_actions_are_htmx_only(client, settings):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    for path in ("prs/open", "prs/delete-branch"):
        assert client.post(f"/projects/1/git/{path}", data={"name": "x"}).status_code == 403


def test_delete_refuses_a_branch_that_moved_since_the_list(repo, gh, hub):
    git(repo, "push", "-q", "origin", "feature/main-menu")
    shown = git(repo, "rev-parse", "HEAD")
    commit(repo, "e.txt", "five\n")
    git(repo, "push", "-q", "origin", "feature/main-menu")
    gh.prs = [merged_pr("feature/main-menu", git(repo, "rev-parse", "HEAD"))]   # merged again
    with pytest.raises(GitHubError, match="changed since the list"):
        pulls.delete_remote_branch(repo, "feature/main-menu", 3, shown)
    assert "feature/main-menu" in git(hub, "branch")


def test_delete_refuses_while_an_open_pr_uses_the_branch(repo, gh, hub):
    git(repo, "push", "-q", "origin", "feature/main-menu")
    tip = git(repo, "rev-parse", "HEAD")
    gh.prs = [merged_pr("feature/main-menu", tip),
              dict(merged_pr("feature/main-menu", tip), number=4, state="OPEN", baseRefName="release")]
    assert all(not pr["can_delete"] for pr in pulls.list_prs(repo))
    with pytest.raises(GitHubError, match="open pull request still uses"):
        pulls.delete_remote_branch(repo, "feature/main-menu", 3, tip)
    assert "feature/main-menu" in git(hub, "branch")


def test_open_pr_uses_githubs_default_branch(repo, gh, hub):
    git(repo, "push", "-q", "origin", "main:trunk")
    git(repo, "push", "-q", "origin", "feature/main-menu")
    gh.default = "trunk"
    pulls.open_pr(repo, "feature/main-menu")
    args = gh.calls[-1]
    assert args[args.index("--base") + 1] == "trunk"


def test_an_open_pr_from_a_fork_does_not_block_deleting(repo, gh, hub):
    git(repo, "push", "-q", "origin", "feature/main-menu")
    tip = git(repo, "rev-parse", "HEAD")
    gh.prs = [merged_pr("feature/main-menu", tip),
              dict(merged_pr("feature/main-menu", "2" * 40, cross=True), number=5, state="OPEN")]
    assert pulls.list_prs(repo)[0]["can_delete"] is True
    pulls.delete_remote_branch(repo, "feature/main-menu", 3, tip)
    assert "feature/main-menu" not in git(hub, "branch")


def test_open_pr_body_without_a_local_default_ref(repo, gh, hub, tmp_path):
    git(repo, "push", "-q", "origin", "feature/main-menu")
    other = tmp_path / "only-feature"
    git(tmp_path, "clone", "-q", "--single-branch", "-b", "feature/main-menu", str(hub), str(other))
    assert git(other, "for-each-ref", "refs/remotes/origin/main", "refs/heads/main") == ""
    pulls.open_pr(other, "feature/main-menu")
    body = gh.calls[-1][gh.calls[-1].index("--body") + 1]
    assert "Run 7" in body and "Run 9" in body


def test_a_failed_fetch_of_the_default_stops_opening(repo, gh):
    git(repo, "push", "-q", "origin", "feature/main-menu")
    gh.default = "trunk"            # GitHub has no trunk branch: the fetch fails
    with pytest.raises(GitError):
        pulls.open_pr(repo, "feature/main-menu")
    assert [call for call in gh.calls if call[:2] == ["pr", "create"]] == []


def test_a_renamed_repo_is_checked_under_its_new_name(repo, gh, hub):
    git(repo, "push", "-q", "origin", "feature/main-menu")
    tip = git(repo, "rev-parse", "HEAD")
    gh.slug = "new-owner/new-name"        # origin still says me/game
    gh.prs = [merged_pr("feature/main-menu", tip),
              dict(merged_pr("feature/main-menu", tip), number=4, state="OPEN")]
    with pytest.raises(GitHubError, match="open pull request still uses"):
        pulls.delete_remote_branch(repo, "feature/main-menu", 3, tip)
    assert "feature/main-menu" in git(hub, "branch")


def test_a_failed_page_of_open_prs_stops_the_delete(repo, gh, hub):
    git(repo, "push", "-q", "origin", "feature/main-menu")
    tip = git(repo, "rev-parse", "HEAD")
    gh.prs = [merged_pr("feature/main-menu", tip)]
    gh.api_error = "HTTP 502 on page 2"
    with pytest.raises(GitHubError, match="page 2"):
        pulls.delete_remote_branch(repo, "feature/main-menu", 3, tip)
    assert "feature/main-menu" in git(hub, "branch")
