"""Revert a run (RV24, Dan 2026-12-21): a new commit that undoes the files
one run changed, beside Accept and Ask for changes on its page.

A run's work is one commit, `hub: run N - title`, right after its snapshot
(app/runs.py). Reverting applies that commit's diff backwards to the files
the run changed, leaving the hub's own record of it (runs/N.md) and
STATE.md as they are. Nothing is forced, as in app/gitops.py: the patch
applies whole or not at all, so if later work changed the same lines,
nothing changes and Dan is told to do it by hand. Callers claim the project
first (no run may commit meanwhile). Deleting this module only removes the
Revert button.
"""

import tempfile
from pathlib import Path

from app.gitops import GitError, check_root, run as git

KEEP = ("STATE.md",)        # the hub rewrites it after every run: never reverted


def message(run_id: int) -> str:
    return f"hub: run {run_id} - "


def revert_message(run_id: int, title: str) -> str:
    return f"hub: revert run {run_id} - {title}"


def find_commit(folder: Path, run_id: int) -> str | None:
    """The run's commit on the checked-out branch, or None."""
    found = [line for line in git(folder, "log", "--format=%H %s", "--fixed-strings",
                                  "--grep", message(run_id)).splitlines()
             if line.split(" ", 1)[1:] and line.split(" ", 1)[1].startswith(message(run_id))]
    return found[0].split(" ", 1)[0] if len(found) == 1 else None


def was_reverted(folder: Path, run_id: int) -> bool:
    return any(line.startswith(f"hub: revert run {run_id} - ")
               for line in git(folder, "log", "--format=%s", "--fixed-strings", "--grep",
                               f"hub: revert run {run_id} - ").splitlines())


def why_not(folder: Path, run_id: int) -> str | None:
    """Why this run can't be reverted now, or None. GitError if git fails."""
    check_root(folder)
    if was_reverted(folder, run_id):
        return "This run was reverted already."
    commit = find_commit(folder, run_id)
    if commit is None:
        return "Its commit isn't on the branch that is checked out, so there is nothing here to revert."
    if not _paths(folder, commit, run_id):
        return "It changed no files."
    if git(folder, "status", "--porcelain").strip():
        return "The project has uncommitted changes. Commit or undo them first (Git tab)."
    return None


def revert(folder: Path, run_id: int, title: str) -> list[str]:
    """Undo the run's files in one new commit; the files reverted. GitError,
    changing nothing, if it can't apply cleanly."""
    reason = why_not(folder, run_id)
    if reason:
        raise GitError(reason)
    commit = find_commit(folder, run_id)
    paths = _paths(folder, commit, run_id)
    with tempfile.TemporaryDirectory() as scratch:
        patch = Path(scratch) / "run.patch"
        git(folder, "diff", "--binary", f"--output={patch}", f"{commit}~1", commit, "--", *paths)
        try:
            git(folder, "apply", "--check", "-R", "--index", str(patch))
        except GitError:
            raise GitError("Later work changed the same lines, so nothing was reverted. "
                           "Undo it by hand, or ask for changes instead.") from None
        git(folder, "apply", "-R", "--index", str(patch))
    git(folder, "commit", "-q", "-m", revert_message(run_id, title))
    return paths


def _paths(folder: Path, commit: str, run_id: int) -> list[str]:
    """The files the run's commit changed, less the hub's own record."""
    names = git(folder, "-c", "core.quotepath=false", "diff", "--name-only", f"{commit}~1", commit).splitlines()
    own = {f"runs/{run_id}.md", f"runs/{run_id}-brief.md", *KEEP}
    return [name for name in names if name and name not in own]
