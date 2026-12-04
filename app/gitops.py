"""Local git for a project's Git panel: branches (GH1).

Runs commit to whichever branch is checked out, so callers must refuse these
actions while the project is busy. Nothing here forces: no `branch -D`, no
`reset`, no `checkout --` of files. Deleting this module only removes the
Git panel.
"""
import os
import shutil
import subprocess
from pathlib import Path

# A missing login must fail with a message, never wait for a password.
_ENV = {"GIT_TERMINAL_PROMPT": "0"}


class GitError(Exception):
    """A git action the hub refused, or one git itself refused."""


def status(folder: Path) -> dict:
    """What the panel shows: the branch, uncommitted changes, every branch."""
    current = _run(folder, "branch", "--show-current").strip() or None
    names = _run(folder, "for-each-ref", "--format=%(refname:short)", "refs/heads").split()
    default = default_branch(folder, names)
    merged = set(_run(folder, "branch", "--format=%(refname:short)", "--merged", default).split()) \
        if default else set()
    changes = _run(folder, "-c", "core.quotepath=false", "status", "--porcelain").splitlines()
    return {
        "branch": current,
        "detached_at": None if current else _run(folder, "rev-parse", "--short", "HEAD").strip(),
        "default": default,
        "changes": len(changes),
        "branches": [
            {"name": name, "current": name == current, "default": name == default,
             "merged": name in merged}
            for name in sorted(names, key=lambda n: (n != default, n.lower()))
        ],
    }


def default_branch(folder: Path, names: list[str] | None = None) -> str | None:
    """The remote's default branch if git knows it, else main, else master."""
    head = _try(folder, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if head and head.startswith("origin/"):
        return head.removeprefix("origin/")
    if names is None:
        names = _run(folder, "for-each-ref", "--format=%(refname:short)", "refs/heads").split()
    return next((name for name in ("main", "master") if name in names), None)


def create_branch(folder: Path, name: str) -> None:
    """A new branch from the current commit, checked out. Uncommitted
    changes come along with it, so nothing is lost."""
    name = check_name(folder, name)
    if name in _branches(folder):
        raise GitError(f"A branch named '{name}' already exists.")
    _run(folder, "switch", "-c", name)


def switch_branch(folder: Path, name: str, save_first: bool = False) -> None:
    """Check out another branch. With uncommitted changes this refuses,
    unless `save_first`: then they are committed on the current branch."""
    if name not in _branches(folder):
        raise GitError(f"There is no branch named '{name}'.")
    if _run(folder, "status", "--porcelain").strip():
        if not save_first:
            raise GitError("There are uncommitted changes. Save them first, then switch.")
        _run(folder, "add", "-A")
        _run(folder, "commit", "-m", f"hub: save before switching to {name}")
    _run(folder, "switch", name)


def delete_branch(folder: Path, name: str) -> None:
    """Delete a local branch whose every commit is already in the default
    branch or the checked-out one. Never the current or default branch.
    (`-D` only after that check: plain `-d` compares with the checked-out
    branch alone, so it refuses a branch merged into main while on another.)"""
    current = _run(folder, "branch", "--show-current").strip()
    default = default_branch(folder)
    if name == current:
        raise GitError(f"'{name}' is checked out. Switch to another branch first.")
    if name == default:
        raise GitError(f"'{name}' is the default branch; the hub does not delete it.")
    if name not in _branches(folder):
        raise GitError(f"There is no branch named '{name}'.")
    targets = [ref for ref in (default, "HEAD") if ref]
    if not any(_try(folder, "merge-base", "--is-ancestor", f"refs/heads/{name}", ref) is not None
               for ref in targets):
        raise GitError(f"'{name}' is not fully merged into {default or 'this branch'}; "
                       "the hub only deletes merged branches.")
    _run(folder, "branch", "-D", name)


def check_name(folder: Path, name: str) -> str:
    """The cleaned name, or GitError if git would not accept it as a branch."""
    name = name.strip()
    if not name or name.startswith("-"):
        raise GitError("Give the branch a name, e.g. feature/menu.")
    if _try(folder, "check-ref-format", "--branch", name) is None:
        raise GitError(f"'{name}' is not a valid branch name (no spaces, '..', '~', '^', ':' or '?').")
    return name


def _branches(folder: Path) -> list[str]:
    return _run(folder, "for-each-ref", "--format=%(refname:short)", "refs/heads").split()


def _try(folder: Path, *args: str) -> str | None:
    """git's output, or None if it failed."""
    try:
        return _run(folder, *args).strip()
    except GitError:
        return None


def _run(folder: Path, *args: str) -> str:
    git = shutil.which("git")
    if git is None:
        raise GitError("git was not found on PATH.")
    try:
        result = subprocess.run(
            [git, *args], cwd=folder, capture_output=True, text=True, encoding="utf-8",
            errors="replace", shell=False, env={**os.environ, **_ENV}, timeout=60,
        )
    except subprocess.TimeoutExpired:
        raise GitError(f"git {args[0]} took over a minute and was stopped.")
    except OSError as exc:      # the folder is gone, or git can't start
        raise GitError(f"git {args[0]} could not run in {folder}: {exc}")
    if result.returncode != 0:
        message = (result.stderr or result.stdout).strip()
        raise GitError(message or f"git {args[0]} failed.")
    return result.stdout
