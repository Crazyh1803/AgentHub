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
from app.procs import NO_WINDOW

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


class RepoMade(GitHubError):
    """create_repo() made the GitHub repo, then a later step failed: making
    it again won't help (Push, or Link with its URL, will)."""


class Diverged(GitHubError):
    """The branch and GitHub's copy both have new commits; a pull can't fast-forward."""


def config(config_file: Path = CONFIG_FILE) -> dict:
    try:
        data = yaml.safe_load(config_file.read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        data = {}
    if not isinstance(data, dict):      # a typo must not break the home page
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
    if result.returncode == 124:     # stopped: say so, not a line it printed first
        return {"found": True, "signed_in": False, "account": None, "detail": result.stderr}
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
    _refuse_secrets(folder, commit, [])
    owner = config()["owner"]
    full = f"{owner}/{name}" if owner else name
    result = _gh(["repo", "create", full, "--public" if public else "--private",
                  "--source", ".", "--remote", REMOTE], cwd=folder, check=False)
    page = next((line for line in result.stdout.split() if line.startswith("https://")), None)
    if result.returncode != 0:
        error = (result.stderr or result.stdout).strip() or "gh repo create failed."
        if page:    # gh prints the new repo's address once it exists, before linking it
            linked = _try(folder, "remote", "get-url", REMOTE)
            if linked is not None:
                try:
                    destination = web_url(_single_destination(folder)) or ""
                except GitHubError:
                    destination = ""
                if destination.lower() == page.rstrip("/").removesuffix(".git").lower():
                    raise RepoMade(f"gh made and linked the repo {page}, then failed: {error} "
                                   "Push from the Git panel.")
                # (origin's own URL isn't shown: it may hold a credential)
                raise RepoMade(f"gh made the repo {page}, then failed: {error} the panel "
                               "can't confirm pushes go only to it (origin, its push URLs or a "
                               "pushInsteadOf rule); check them in a terminal.")
            raise RepoMade(f"gh made the repo {page}, then failed: {error} Use Link existing "
                           "repo with its URL.")
        raise GitHubError(error)
    url = _try(folder, "remote", "get-url", REMOTE)
    if url is None:
        raise RepoMade(f"gh made the repo {page or full} but did not link it; "
                          "use Link existing repo with its URL.")
    try:
        push(folder)
    except GitError as exc:
        raise RepoMade(f"The repo {page or url} was made and linked, but the first push "
                       f"failed: {exc} Push again from the Git panel.")
    return page or web_url(url) or url


def push(folder: Path) -> str:
    """Push the checked-out branch to the same name on GitHub. Only ever a
    fast-forward: GitHub's tip must be in this branch, and the push holds a
    lease on it, so it fails if GitHub's branch changed after the hub looked.
    Sets the branch's upstream the first time. Returns a message for the panel."""
    gitops.check_root(folder)
    branch = _branch_or_refuse(folder)
    _remote_or_refuse(folder)
    ref = f"refs/heads/{branch}"
    # One destination, read once: the tip lookup and the push both use this
    # URL, so a remote changed meanwhile can't add a destination.
    url = _single_destination(folder)
    # One commit is checked and that same commit is pushed: a commit made
    # meanwhile (in a terminal) is not sent unchecked.
    commit = gitops.run(folder, "rev-parse", "--verify", f"{ref}^{{commit}}").strip()
    pull_first = GitHubError(f"GitHub has commits on {branch} that this folder doesn't. "
                             "Pull first, then push.")
    remote_tip = _remote_tip(folder, url, ref)
    if remote_tip is not None and _try(folder, "merge-base", "--is-ancestor", remote_tip, commit) is None:
        raise pull_first       # not here, or not in this branch: never overwritten
    # What GitHub's branch already has needn't be checked again; nothing
    # else is assumed to be there.
    _refuse_secrets(folder, commit, [remote_tip] if remote_tip else [])
    first = _try(folder, "rev-parse", "--verify", "-q", f"{ref}@{{upstream}}") is None
    tracking = f"refs/remotes/{REMOTE}/{branch}"
    tracking_before = _try(folder, "rev-parse", "--verify", "-q", tracking) or ""
    try:
        # The lease is the tip checked above (or "no such branch"); with that
        # tip in this branch, the push is a fast-forward, never a forced one.
        gitops.run(folder, "push", f"--force-with-lease={ref}:{remote_tip or ''}", url,
                   f"{commit}:{ref}", timeout=NETWORK_TIMEOUT_S)
    except GitError as exc:
        text = str(exc)
        if "rejected" in text and ("fetch first" in text or "non-fast-forward" in text
                                   or "stale info" in text):
            raise pull_first
        raise GitHubError(f"The push failed: {text}")
    message = f"Pushed {branch} to GitHub."
    try:
        # A push to a URL leaves origin/<branch> alone; the panel's ahead and
        # behind come from it, and the upstream points at it. Only if origin
        # is still that URL, and only from the value seen before the push
        # (a fetch meanwhile wins).
        if _try(folder, "remote", "get-url", REMOTE) != url:
            raise GitError("origin points somewhere else now")
        if _try(folder, "rev-parse", "--verify", "-q", tracking) != commit:    # git 2.56 moves it itself
            gitops.run(folder, "update-ref", tracking, commit, tracking_before)
        if first:
            gitops.run(folder, "branch", f"--set-upstream-to={REMOTE}/{branch}", branch)
    except GitError as exc:
        message += f" Its upstream (origin/{branch}) could not be set: {exc}"
    return message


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


def _refuse_secrets(folder: Path, commit: str, known: list[str]) -> None:
    """Refuse to send a secret-looking file: one in `commit`'s tree, or one
    added or changed in its history apart from what the `known` commits
    (on GitHub already) hold. Merges count against each parent, so a file
    added while resolving one is seen."""
    tip = gitops.run(folder, "-c", "core.quotepath=false", "ls-tree", "-r", "-z",
                     "--name-only", commit).split(NUL)
    found = secret_files([path for path in tip if path])
    if found:
        raise GitHubError(f"Not sent: {', '.join(found[:5])} look(s) like secrets. Untrack "
                          f"with `git rm --cached <file>`, add it to .gitignore and commit, "
                          "then try again.")
    history = gitops.run(folder, "-c", "core.quotepath=false", "log", "-z", "--format=",
                         "--name-only", "--no-renames", "--diff-merges=separate",
                         "--diff-filter=AMC", commit, "--not", *known).split(NUL)
    found = secret_files([path.strip(chr(10)) for path in history if path.strip(chr(10))])
    if found:
        raise GitHubError(f"Not sent: an earlier commit in this branch's history holds "
                          f"{', '.join(found[:5])}, which look(s) like secrets, and GitHub's "
                          "branch doesn't have it yet. That commit must be rewritten first; the "
                          "hub won't do that. Ask an agent, or do it in a terminal.")


def _remote_tip(folder: Path, url: str, ref: str) -> str | None:
    """GitHub's commit for `ref` now (asked, not the local origin/* copy,
    which can be stale), or None if GitHub has no such branch."""
    listing = gitops.run(folder, "ls-remote", url, ref, timeout=NETWORK_TIMEOUT_S)
    for line in listing.split(chr(10)):
        parts = line.split()
        if len(parts) == 2 and parts[1] == ref:
            return parts[0]
    return None


def _single_destination(folder: Path) -> str:
    """origin's URL, if pushes to origin go there and nowhere else: a remote
    can have extra push URLs (push sends to each), and a pushInsteadOf rule
    would send a push elsewhere than ls-remote looked. Else GitHubError."""
    fetch = _try(folder, "remote", "get-url", REMOTE)
    pushes = (_try(folder, "remote", "get-url", "--push", "--all", REMOTE) or "").split(chr(10))
    rewrites = _try(folder, "config", "--get-regexp", r"^url\..*\.pushinsteadof$")
    if fetch is None or [url.strip() for url in pushes if url.strip()] != [fetch] or rewrites:
        raise GitHubError("origin pushes somewhere other than (or besides) its own URL; the "
                          "hub pushes to one place only. Push from a terminal, or remove the "
                          "extra push URLs.")
    return fetch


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
    # GH_HOST: every gh call is about github.com, whatever gh's own default host.
    env = {**os.environ, "GH_HOST": "github.com", "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1",
           "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
    try:
        result = subprocess.run([gh, *args], cwd=cwd, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", env=env, shell=False,
                                timeout=NETWORK_TIMEOUT_S, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired as exc:
        stopped = f"gh {args[0]} took over {NETWORK_TIMEOUT_S} seconds and was stopped."
        if check:
            raise GitHubError(stopped)
        # What gh printed before it was stopped still counts (the address
        # of a repo it already made).
        out = exc.stdout or ""
        if isinstance(out, bytes):
            out = out.decode("utf-8", errors="replace")
        return subprocess.CompletedProcess([gh, *args], 124, out, stopped)
    except OSError as exc:
        raise GitHubError(f"gh {args[0]} could not run: {exc}")
    if check and result.returncode != 0:
        message = (result.stderr or result.stdout).strip()
        raise GitHubError(message or f"gh {args[0]} failed.")
    return result
