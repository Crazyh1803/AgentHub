"""Pull requests for a project's Git panel (GH5): open one from a branch,
list them with links, and delete a branch on GitHub once its pull request
is merged. Everything goes through `gh` (see app/github.py); the branch
deletion is a git push of the deletion, leased on the exact commit checked.
Deleting this module only removes the Pull requests part of the panel.
"""
import json
import re
import urllib.parse
from pathlib import Path

from app import github, gitops
from app.gitops import GitError
from app.github import GitHubError

LIST_LIMIT = 30
RUN_COMMIT = re.compile(r"hub: run (\d+) - (.*)")


def repo_slug(folder: Path) -> str:
    """owner/name of the linked github.com repo, or GitHubError."""
    url = github._try(folder, "remote", "get-url", github.REMOTE)
    page = github.web_url(url) if url else None
    if page is None:
        raise GitHubError("Pull requests need the project linked to a github.com repo.")
    return page.removeprefix("https://github.com/")


def list_prs(folder: Path) -> list[dict]:
    """The latest pull requests, newest first. `can_delete`: merged, from
    this repo, and its branch is still on GitHub at the commit that was
    merged, so deleting it loses nothing."""
    slug = repo_slug(folder)
    result = github._gh(["pr", "list", "--repo", slug, "--state", "all", "--limit", str(LIST_LIMIT),
                         "--json", "number,title,url,state,headRefName,baseRefName,headRefOid,"
                         "isCrossRepository"], cwd=folder)
    prs = _parse(result.stdout)
    heads = _remote_heads(folder)
    default = github_default(folder, slug)
    still_open = {pr.get("headRefName") for pr in prs
                  if pr.get("state") == "OPEN" and not pr.get("isCrossRepository")}
    for pr in prs:
        branch = pr.get("headRefName", "")
        pr["on_github"] = branch in heads and not pr.get("isCrossRepository")
        # The delete itself checks again: this list holds only the latest ones.
        pr["can_delete"] = (pr.get("state") == "MERGED" and pr["on_github"] and branch != default
                            and branch not in still_open
                            and heads.get(branch) == pr.get("headRefOid"))
    return prs


def github_default(folder: Path, slug: str) -> str:
    """GitHub's default branch for the repo (not the local guess, which can
    be out of date)."""
    return repo_info(folder, slug)["default"]


def repo_info(folder: Path, slug: str) -> dict:
    """The repo as GitHub knows it now: its id, its current owner/name (gh
    follows a rename, so an old origin URL still finds it) and its default
    branch."""
    data = _parse("[" + github._gh(["repo", "view", slug, "--json",
                                    "id,nameWithOwner,defaultBranchRef"], cwd=folder).stdout + "]")
    info = data[0] if data else {}
    default = (info.get("defaultBranchRef") or {}).get("name")
    if not default or not info.get("id") or not info.get("nameWithOwner"):
        raise GitHubError("GitHub didn't say which repo this is or which branch is its default.")
    return {"id": info["id"], "slug": info["nameWithOwner"], "default": default}


def open_pr(folder: Path, branch: str) -> str:
    """Open a pull request from `branch` into the default branch. The branch
    must be on GitHub exactly as it is here. Returns the pull request's URL."""
    gitops.check_root(folder)
    slug = repo_slug(folder)
    default = github_default(folder, slug)
    if branch == default:
        raise GitHubError(f"'{branch}' is the default branch; pick a branch to merge into it.")
    ref = f"refs/heads/{branch}"
    local = github._try(folder, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}")
    if local is None:
        raise GitHubError(f"There is no branch named '{branch}'.")
    remote = github._remote_tip(folder, github.REMOTE, ref)
    if remote is None:
        raise GitHubError(f"{branch} isn't on GitHub yet. Switch to it and Push first.")
    if remote != local:
        raise GitHubError(f"GitHub's {branch} isn't the same as yours. Switch to it and Push "
                          "(or Pull) first.")
    # GitHub's default branch, fetched, so the body compares against it.
    gitops.run(folder, "fetch", "--no-tags", github.REMOTE,
               f"+refs/heads/{default}:refs/remotes/{github.REMOTE}/{default}",
               timeout=github.NETWORK_TIMEOUT_S)
    result = github._gh(["pr", "create", "--repo", slug, "--base", default, "--head", branch,
                         "--title", title_for(branch), "--body", body_for(folder, branch, default)],
                        cwd=folder)
    url = next((word for word in result.stdout.split() if word.startswith("https://")), None)
    return url or result.stdout.strip()


def delete_remote_branch(folder: Path, branch: str, number: int, oid: str) -> None:
    """Delete `branch` on GitHub, as the list showed it: pull request
    `number`, from this repo, merged at commit `oid`, and GitHub's branch
    still at `oid`. Not while an open pull request uses the branch (deleting
    it would close that one), and never the default branch."""
    gitops.check_root(folder)
    slug = repo_slug(folder)
    repo = repo_info(folder, slug)
    if branch == repo["default"]:
        raise GitHubError("The default branch is never deleted.")
    ref = f"refs/heads/{branch}"
    url = github._single_destination(folder)
    tip = github._remote_tip(folder, url, ref)
    if tip is None:
        raise GitHubError(f"GitHub has no branch {branch}; nothing to delete.")
    if tip != oid:
        raise GitHubError(f"{branch} on GitHub has changed since the list was shown, so it was "
                          "not deleted. Refresh and look again.")
    shown = _parse("[" + github._gh(
        ["pr", "view", str(number), "--repo", slug, "--json",
         "number,state,headRefName,headRefOid,isCrossRepository"], cwd=folder).stdout + "]")
    if not any(pr.get("state") == "MERGED" and pr.get("headRefName") == branch
               and pr.get("headRefOid") == oid and not pr.get("isCrossRepository") for pr in shown):
        raise GitHubError(f"Pull request #{number} isn't a merged one from {branch} at its "
                          "current commit, so the branch was not deleted.")
    # Asked last, right before the push. GitHub has no guard a push can
    # carry, so a pull request opened in the second between is not seen.
    _refuse_if_open(folder, repo, branch)
    try:
        # The lease: deleted only if GitHub's branch is still the commit shown.
        gitops.run(folder, "push", f"--force-with-lease={ref}:{tip}", url, f":{ref}",
                   timeout=github.NETWORK_TIMEOUT_S)
    except GitError as exc:
        raise GitHubError(f"GitHub's {branch} was not deleted: {exc}")
    tracking = f"refs/remotes/{github.REMOTE}/{branch}"
    if github._try(folder, "rev-parse", "--verify", "-q", tracking) == tip:
        github._try(folder, "update-ref", "-d", tracking, tip)


def _refuse_if_open(folder: Path, repo: dict, branch: str) -> None:
    """An open pull request from this repo's `branch` (any base, however old)
    would be closed by deleting the branch."""
    # The REST API filters by owner:branch and pages through every match
    # (gh fails if a page can't be read). Owner and repo are GitHub's
    # current ones (repo_info), and each head repo is matched by its node id,
    # which a rename doesn't change.
    owner = repo["slug"].split("/", 1)[0]
    head = urllib.parse.quote(f"{owner}:{branch}", safe="")
    result = github._gh(["api", "--hostname", "github.com", "--paginate",
                         f"repos/{repo['slug']}/pulls?state=open&head={head}&per_page=100",
                         "--jq", ".[].head.repo.node_id"], cwd=folder)
    ids = [line.strip() for line in result.stdout.split(chr(10)) if line.strip()]
    if repo["id"] in ids:
        raise GitHubError(f"An open pull request still uses {branch}; deleting it would close "
                          "that one, so it was not deleted.")


def title_for(branch: str) -> str:
    """feature/main-menu -> Main menu"""
    words = re.sub(r"[-_]+", " ", branch.rsplit("/", 1)[-1]).strip()
    return (words[:1].upper() + words[1:]) or branch


def body_for(folder: Path, branch: str, default: str) -> str:
    """The pull request's text: the hub runs whose commits are on the branch
    and not on the default one (GitHub's copy if this folder has it)."""
    base = next((ref for ref in (f"refs/remotes/{github.REMOTE}/{default}", f"refs/heads/{default}")
                 if github._try(folder, "rev-parse", "--verify", "-q", ref) is not None), None)
    exclude = [base] if base else [f"--remotes={github.REMOTE}"]
    subjects = gitops.run(folder, "log", "--reverse", "--format=%s", f"refs/heads/{branch}",
                          "--not", *exclude).split(chr(10))
    runs = [match for match in map(RUN_COMMIT.fullmatch, subjects) if match]
    lines = ["Opened from Agent Hub.", ""]
    if runs:
        lines.append("Hub runs on this branch:")
        lines += [f"- Run {match.group(1)}: {match.group(2)}" for match in runs]
    else:
        lines.append("No hub runs on this branch.")
    return chr(10).join(lines)


def _remote_heads(folder: Path) -> dict[str, str]:
    listing = gitops.run(folder, "ls-remote", "--heads", github.REMOTE,
                         timeout=github.NETWORK_TIMEOUT_S)
    heads = {}
    for line in listing.split(chr(10)):
        parts = line.split()
        if len(parts) == 2 and parts[1].startswith("refs/heads/"):
            heads[parts[1].removeprefix("refs/heads/")] = parts[0]
    return heads


def _parse(text: str) -> list[dict]:
    try:
        data = json.loads(text or "[]")
    except ValueError:
        raise GitHubError("gh gave an answer the hub couldn't read.")
    return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []
