"""GitHub for a project's Git panel (GH3): link a repo or create one, push,
pull, and merge GitHub's changes when both sides have new commits.

GitHub goes through the `gh` CLI, which Dan signs in to once in a terminal
(`gh auth login`, then `gh auth setup-git` so plain git can push). The hub
never sees or stores a token. Nothing here forces: no `push --force`.
Settings: config/github.yaml. Deleting this module only removes the GitHub
part of the Git panel and the Settings line.
"""
import fnmatch
import os
import re
import shutil
import subprocess
from pathlib import Path

import yaml

from app import gitops
from app.gitops import GitError
from app.settings import ROOT

CONFIG_FILE = ROOT / "config" / "github.yaml"
NETWORK_TIMEOUT_S = 120
NUL = chr(0)
REMOTE = "origin"

# Files that are never pushed. Matched on the file name, case ignored.
SECRET_NAMES = [".env", "client_secret*.json", "*.pem", "*.key", "id_rsa*", "id_ed25519*",
                "id_ecdsa*"]
NOT_SECRET = ["*.pub", ".env.example", ".env.sample", ".env.template"]

_URL = [
    re.compile(r"https://[A-Za-z0-9.-]+(:[0-9]+)?/[A-Za-z0-9._~/-]+"),   # no user:token@ part
    re.compile(r"ssh://git@[A-Za-z0-9.-]+(:[0-9]+)?/[A-Za-z0-9._~/-]+"),
    re.compile(r"git@[A-Za-z0-9.-]+:[A-Za-z0-9._~/-]+"),
]
_REPO_NAME = re.compile(r"[A-Za-z0-9._-]{1,100}")


class GitHubError(GitError):
    """A GitHub action the hub refused, or one gh or git refused."""


class Diverged(GitHubError):
    """The branch and GitHub's copy both have new commits; a pull can't fast-forward."""


def config(config_file: Path = CONFIG_FILE) -> dict:
    try:
        data = yaml.safe_load(config_file.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        data = {}
    return {"public": str(data.get("visibility") or "private").lower() == "public",
            "owner": str(data.get("owner") or "").strip()}


def cli_status() -> dict:
    """For Settings: is gh installed, is it signed in, as whom."""
    gh = shutil.which("gh")
    if gh is None:
        return {"found": False, "signed_in": False, "account": None, "detail": ""}
    try:
        result = _gh(["auth", "status", "--hostname", "github.com"], cwd=None, check=False)
    except GitHubError as exc:
        return {"found": True, "signed_in": False, "account": None, "detail": str(exc)}
    text = (result.stdout + result.stderr).strip()
    account = re.search(r"account (\S+)", text)
    return {"found": True, "signed_in": result.returncode == 0,
            "account": account.group(1) if account and result.returncode == 0 else None,
            "detail": "" if result.returncode == 0 else text.splitlines()[0] if text else ""}


def remote_state(folder: Path) -> dict:
    """What the panel shows about GitHub, from local git only (no network):
    the linked URL, and how far the branch is ahead of and behind the copy
    the last push, pull or fetch saw."""
    url = _try(folder, "remote", "get-url", REMOTE)
    state = {"url": url, "web_url": web_url(url) if url else None, "on_remote": False,
             "ahead": 0, "behind": 0}
    branch = gitops.current_branch(folder) if url else None
    if branch is None:
        return state
    tracking = f"refs/remotes/{REMOTE}/{branch}"
    if _try(folder, "rev-parse", "--verify", "-q", f"{tracking}^{{commit}}") is None:
        return state
    counts = _try(folder, "rev-list", "--left-right", "--count", f"HEAD...{tracking}")
    if counts:
        ahead, behind = counts.split()
        state |= {"on_remote": True, "ahead": int(ahead), "behind": int(behind)}
    return state


def web_url(url: str) -> str | None:
    """The repo's page for a github.com remote URL, else None."""
    match = re.fullmatch(r"(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
                         r"([A-Za-z0-9._-]+/[A-Za-z0-9._-]+?)(?:\.git)?/?", url.strip())
    return f"https://github.com/{match.group(1)}" if match else None


def check_url(url: str) -> str:
    """The cleaned URL, or GitHubError. Only https and ssh remotes: no local
    paths or other transports, and no user:token@ in the URL."""
    url = url.strip()
    if not any(pattern.fullmatch(url) for pattern in _URL):
        raise GitHubError("Give the repo's https or ssh URL, e.g. "
                          "https://github.com/you/my-game.git (no token in it).")
    return url


def check_repo_name(name: str) -> str:
    name = name.strip().removesuffix(".git")
    if not _REPO_NAME.fullmatch(name) or name in {".", ".."}:
        raise GitHubError("A GitHub repo name uses letters, digits, '.', '-' and '_' only.")
    return name


def suggested_name(folder: Path) -> str:
    """The folder name, made into a valid repo name."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", folder.name).strip("-.") or "project"


def link(folder: Path, url: str) -> None:
    """Make an existing repo this project's GitHub copy (remote `origin`),
    after checking the hub can reach it."""
    gitops.check_root(folder)
    url = check_url(url)
    _refuse_if_linked(folder)
    gitops.run(folder, "remote", "add", REMOTE, url)
    try:
        gitops.run(folder, "ls-remote", "--heads", REMOTE, timeout=NETWORK_TIMEOUT_S)
    except GitError as exc:
        _try(folder, "remote", "remove", REMOTE)
        raise GitHubError(f"Could not reach {url}, so it was not linked: {exc}")


def create_repo(folder: Path, name: str, public: bool = False) -> str:
    """Create a GitHub repo with gh, link it as `origin` and push the
    checked-out branch to it. Returns the repo's page."""
    gitops.check_root(folder)
    name = check_repo_name(name)
    _refuse_if_linked(folder)
    branch = _branch_or_refuse(folder)
    commit = _try(folder, "rev-parse", "--verify", "-q", f"refs/heads/{branch}^{{commit}}")
    if commit is None:
        raise GitHubError("There are no commits yet; commit something first.")
    _refuse_secrets(folder, commit, linked=False)
    owner = config()["owner"]
    full = f"{owner}/{name}" if owner else name
    result = _gh(["repo", "create", full, "--public" if public else "--private",
                  "--source", ".", "--remote", REMOTE], cwd=folder)
    page = next((line for line in result.stdout.split() if line.startswith("https://")), None)
    url = _try(folder, "remote", "get-url", REMOTE)
    if url is None:
        raise GitHubError(f"gh made the repo {page or full} but did not link it; "
                          "use Link existing repo with its URL.")
    try:
        push(folder)
    except GitError as exc:
        raise GitHubError(f"The repo {page or url} was made and linked, but the first push "
                          f"failed: {exc}")
    return page or web_url(url) or url


def push(folder: Path) -> str:
    """Push the checked-out branch to the same name on GitHub, never forced.
    Sets it as the branch's upstream the first time. Returns the branch."""
    gitops.check_root(folder)
    branch = _branch_or_refuse(folder)
    _remote_or_refuse(folder)
    ref = f"refs/heads/{branch}"
    # One commit is checked and that same commit is pushed: a commit made
    # meanwhile (in a terminal) is not sent unchecked.
    commit = gitops.run(folder, "rev-parse", "--verify", f"{ref}^{{commit}}").strip()
    _refuse_secrets(folder, commit)
    first = _try(folder, "rev-parse", "--verify", "-q", f"{ref}@{{upstream}}") is None
    try:
        gitops.run(folder, "push", REMOTE, f"{commit}:{ref}", timeout=NETWORK_TIMEOUT_S)
    except GitError as exc:
        text = str(exc)
        if "rejected" in text and ("fetch first" in text or "non-fast-forward" in text):
            raise GitHubError(f"GitHub has commits on {branch} that this folder doesn't. "
                              "Pull first, then push.")
        raise GitHubError(f"The push failed: {text}")
    if first:
        # The push set the remote-tracking ref, so the upstream can point at it.
        _try(folder, "branch", f"--set-upstream-to={REMOTE}/{branch}", branch)
    return branch


def pull(folder: Path) -> str:
    """Get GitHub's commits for the checked-out branch: a fast-forward only.
    If both sides have new commits, raise Diverged; the panel then offers
    merge_remote(). Returns a message for the panel."""
    branch, commit = _fetch(folder)
    if _try(folder, "merge-base", "--is-ancestor", commit, "HEAD") is not None:
        return f"{branch} is up to date with GitHub."
    head = gitops.run(folder, "rev-parse", "--verify", "HEAD").strip()
    if _try(folder, "merge-base", "--is-ancestor", head, commit) is None:
        raise Diverged(f"{branch} and GitHub's {branch} both have new commits, so it can't "
                       "simply move forward. Use Merge GitHub changes to join them.")
    gitops.fast_forward(folder, commit, f"{REMOTE}/{branch}")
    return f"Pulled GitHub's changes into {branch}."


def merge_remote(folder: Path) -> str:
    """Merge GitHub's copy of the checked-out branch into it (after a pull
    found both sides moved). A conflict is undone and its files listed."""
    branch, commit = _fetch(folder)
    gitops.merge_commit(folder, commit, f"{REMOTE}/{branch}")
    return f"Merged GitHub's changes into {branch}. Push to send the merge to GitHub."


def secret_files(paths: list[str]) -> list[str]:
    """The paths whose file name looks like a secret."""
    def secret(path: str) -> bool:
        name = path.rsplit("/", 1)[-1].lower()
        if any(fnmatch.fnmatchcase(name, pattern) for pattern in NOT_SECRET):
            return False
        return (any(fnmatch.fnmatchcase(name, pattern) for pattern in SECRET_NAMES)
                or name.startswith(".env."))
    return sorted({path for path in paths if secret(path)})


def _refuse_secrets(folder: Path, commit: str, linked: bool = True) -> None:
    """Refuse to send a secret-looking file: one in `commit`'s tree, or one
    added or changed in a commit GitHub doesn't have yet (merges included,
    against each parent, so a file added while resolving one is seen)."""
    tip = gitops.run(folder, "-c", "core.quotepath=false", "ls-tree", "-r", "-z",
                     "--name-only", commit).split(NUL)
    found = secret_files([path for path in tip if path])
    if found:
        raise GitHubError(f"Not sent: {', '.join(found[:5])} look(s) like secrets. Untrack "
                          f"with `git rm --cached <file>`, add it to .gitignore and commit, "
                          "then try again.")
    history = gitops.run(folder, "-c", "core.quotepath=false", "log", "-z", "--format=",
                         "--name-only", "--no-renames", "--diff-merges=separate",
                         "--diff-filter=AMC", commit, "--not",
                         *(_on_remote(folder) if linked else [])).split(NUL)
    found = secret_files([path.strip(chr(10)) for path in history if path.strip(chr(10))])
    if found:
        raise GitHubError(f"Not sent: an earlier commit not on GitHub yet holds "
                          f"{', '.join(found[:5])}, which look(s) like secrets. That commit must "
                          "be rewritten first; the hub won't do that. Ask an agent, or do it in "
                          "a terminal.")


def _on_remote(folder: Path) -> list[str]:
    """The commits GitHub has now (asked, not the local origin/* copies,
    which can be stale), as far as this folder knows them. If pushes go to
    another URL than fetches, nothing is assumed to be there."""
    if _try(folder, "remote", "get-url", "--push", REMOTE) != _try(folder, "remote", "get-url", REMOTE):
        return []
    listing = gitops.run(folder, "ls-remote", "--heads", "--tags", REMOTE, timeout=NETWORK_TIMEOUT_S)
    commits = {line.split()[0] for line in listing.split(chr(10)) if line.strip()}
    return sorted(c for c in commits if _try(folder, "cat-file", "-e", f"{c}^{{commit}}") is not None)


def _fetch(folder: Path) -> tuple[str, str]:
    """Fetch GitHub's copy of the checked-out branch. Returns the branch and
    the commit GitHub has for it."""
    gitops.check_root(folder)
    branch = _branch_or_refuse(folder)
    _remote_or_refuse(folder)
    ref = f"refs/heads/{branch}"
    tracking = f"refs/remotes/{REMOTE}/{branch}"
    if not gitops.run(folder, "ls-remote", "--heads", REMOTE, ref,
                      timeout=NETWORK_TIMEOUT_S).strip():
        raise GitHubError(f"GitHub has no {branch} yet. Push it first.")
    # "+": the remote-tracking copy follows GitHub even after a forced push
    # there; no local branch or file is touched by a fetch.
    gitops.run(folder, "fetch", "--no-tags", REMOTE, f"+{ref}:{tracking}",
               timeout=NETWORK_TIMEOUT_S)
    return branch, gitops.run(folder, "rev-parse", "--verify", f"{tracking}^{{commit}}").strip()


def _branch_or_refuse(folder: Path) -> str:
    branch = gitops.current_branch(folder)
    if branch is None:
        raise GitHubError("Not on a branch; switch to one first.")
    return branch


def _remote_or_refuse(folder: Path) -> None:
    if _try(folder, "remote", "get-url", REMOTE) is None:
        raise GitHubError("This project isn't linked to GitHub yet.")


def _refuse_if_linked(folder: Path) -> None:
    url = _try(folder, "remote", "get-url", REMOTE)
    if url is not None:
        raise GitHubError(f"This project is already linked to {url}.")


def _try(folder: Path, *args: str) -> str | None:
    try:
        return gitops.run(folder, *args).strip()
    except GitError:
        return None


def _gh(args: list[str], cwd: Path | None, check: bool = True) -> subprocess.CompletedProcess:
    gh = shutil.which("gh")
    if gh is None:
        raise GitHubError("The GitHub CLI (gh) was not found. Install it, then run "
                          "`gh auth login` in a terminal.")
    env = {**os.environ, "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1",
           "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    try:
        result = subprocess.run([gh, *args], cwd=cwd, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", env=env, shell=False,
                                timeout=NETWORK_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise GitHubError(f"gh {args[0]} took over {NETWORK_TIMEOUT_S} seconds and was stopped.")
    except OSError as exc:
        raise GitHubError(f"gh {args[0]} could not run: {exc}")
    if check and result.returncode != 0:
        message = (result.stderr or result.stdout).strip()
        raise GitHubError(message or f"gh {args[0]} failed.")
    return result
