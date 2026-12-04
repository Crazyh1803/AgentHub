"""Pull requests for a project's Git panel (GH5): open one from a branch,
list them with links, and delete a branch on GitHub once its pull request
is merged. Everything goes through `gh` (see app/github.py); the branch
deletion is a git push of the deletion, leased on the exact commit checked.
Deleting this module only removes the Pull requests part of the panel.
"""
import json
import re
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
    default = gitops.default_branch(folder)
    for pr in prs:
        branch = pr.get("headRefName", "")
        pr["on_github"] = branch in heads and not pr.get("isCrossRepository")
        pr["can_delete"] = (pr.get("state") == "MERGED" and pr["on_github"] and branch != default
                            and heads.get(branch) == pr.get("headRefOid"))
    return prs


def open_pr(folder: Path, branch: str) -> str:
    """Open a pull request from `branch` into the default branch. The branch
    must be on GitHub exactly as it is here. Returns the pull request's URL."""
    gitops.check_root(folder)
    slug = repo_slug(folder)
    default = gitops.default_branch(folder)
    if default is None:
        raise GitHubError("This project has no main or master branch to open a pull request into.")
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
    result = github._gh(["pr", "create", "--repo", slug, "--base", default, "--head", branch,
                         "--title", title_for(branch), "--body", body_for(folder, branch, default)],
                        cwd=folder)
    url = next((word for word in result.stdout.split() if word.startswith("https://")), None)
    return url or result.stdout.strip()


def delete_remote_branch(folder: Path, branch: str) -> None:
    """Delete `branch` on GitHub, only if a pull request from it was merged
    and GitHub's branch is still at that commit. Never the default branch."""
    gitops.check_root(folder)
    slug = repo_slug(folder)
    if branch == gitops.default_branch(folder):
        raise GitHubError("The default branch is never deleted.")
    ref = f"refs/heads/{branch}"
    url = github._single_destination(folder)
    tip = github._remote_tip(folder, url, ref)
    if tip is None:
        raise GitHubError(f"GitHub has no branch {branch}; nothing to delete.")
    merged = _parse(github._gh(["pr", "list", "--repo", slug, "--head", branch, "--state", "merged",
                                "--json", "headRefOid,isCrossRepository"], cwd=folder).stdout)
    if not any(pr.get("headRefOid") == tip and not pr.get("isCrossRepository") for pr in merged):
        raise GitHubError(f"{branch} on GitHub has no merged pull request at its current commit, "
                          "so it was not deleted.")
    try:
        # The lease: deleted only if GitHub's branch is still the commit checked.
        gitops.run(folder, "push", f"--force-with-lease={ref}:{tip}", url, f":{ref}",
                   timeout=github.NETWORK_TIMEOUT_S)
    except GitError as exc:
        raise GitHubError(f"GitHub's {branch} was not deleted: {exc}")
    tracking = f"refs/remotes/{github.REMOTE}/{branch}"
    if github._try(folder, "rev-parse", "--verify", "-q", tracking) == tip:
        github._try(folder, "update-ref", "-d", tracking, tip)


def title_for(branch: str) -> str:
    """feature/main-menu -> Main menu"""
    words = re.sub(r"[-_]+", " ", branch.rsplit("/", 1)[-1]).strip()
    return (words[:1].upper() + words[1:]) or branch


def body_for(folder: Path, branch: str, default: str) -> str:
    """The pull request's text: the hub runs whose commits are on the branch."""
    subjects = gitops.run(folder, "log", "--reverse", "--format=%s",
                          f"refs/heads/{default}..refs/heads/{branch}").split(chr(10))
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
