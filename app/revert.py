"""Revert a run (RV24, Dan 2026-12-21): a new commit that undoes the files
one run changed, beside Accept and Ask for changes on its page.

A run's work is one commit, `hub: run N - title`, right after its snapshot
(app/runs.py). Reverting applies that commit's diff backwards to the files
the run changed, leaving the hub's own record of it (runs/N.md) and
STATE.md as they are. Nothing is forced, as in app/gitops.py: the patch
applies whole or not at all, so if later work changed the same lines,
nothing changes and Dan is told to do it by hand. If the commit itself is
refused (a hook, signing), the patch is applied forwards again, so the
project is as it was. Paths are literal (never git pathspec patterns) and
renames are two paths, so a rename is undone whole. Callers claim the
project first (no run commits meanwhile). Deleting this module only removes
the Revert button.
"""

import tempfile
from pathlib import Path

from app.gitops import GitError, check_root, run, unfinished

KEEP = ("STATE.md",)        # the hub rewrites it after every run: never reverted
NUL = chr(0)


def git(folder: Path, *args: str) -> str:
    """git with every path literal: `[S]TATE.md` names that file, not STATE.md."""
    return run(folder, "--literal-pathspecs", *args)


def message(run_id: int) -> str:
    return f"hub: run {run_id} - "


def revert_message(run_id: int, title: str) -> str:
    return f"hub: revert run {run_id} - {title}"


def _subjects(folder: Path, start: str) -> list[tuple[str, str]]:
    found = git(folder, "log", "--format=%H %s", "--fixed-strings", "--grep", start).splitlines()
    return [(sha, subject) for sha, _, subject in (line.partition(" ") for line in found)
            if subject.startswith(start)]


def find_commit(folder: Path, run_id: int) -> str | None:
    """The run's commit on the checked-out branch, or None."""
    found = _subjects(folder, message(run_id))
    return found[0][0] if len(found) == 1 else None


def was_reverted(folder: Path, run_id: int) -> bool:
    return bool(_subjects(folder, f"hub: revert run {run_id} - "))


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
    half = unfinished(folder)
    if half:
        return f"A {half} is unfinished in this project. Finish or abort it first."
    if git(folder, "status", "--porcelain").strip():
        return "The project has uncommitted changes. Commit or undo them first (Git tab)."
    return None


def revert(folder: Path, run_id: int, title: str) -> list[str]:
    """Undo the run's files in one new commit; the files reverted. GitError,
    with the project as it was, if it can't be done cleanly."""
    reason = why_not(folder, run_id)
    if reason:
        raise GitError(reason)
    head = git(folder, "rev-parse", "HEAD").strip()
    commit = find_commit(folder, run_id)
    paths = _paths(folder, commit, run_id)
    with tempfile.TemporaryDirectory() as scratch:
        patch = str(Path(scratch) / "run.patch")
        git(folder, "diff", "--binary", "--no-renames", f"--output={patch}", f"{commit}~1", commit, "--", *paths)
        try:
            git(folder, "apply", "--check", "-R", "--index", patch)
        except GitError:
            raise GitError("Later work changed the same lines, so nothing was reverted. "
                           "Undo it by hand, or ask for changes instead.") from None
        git(folder, "apply", "-R", "--index", patch)
        try:
            if git(folder, "rev-parse", "HEAD").strip() != head:
                raise GitError("The branch moved while reverting.")
            # Only these paths: anything else staged meanwhile stays out of it.
            git(folder, "commit", "-q", "-m", revert_message(run_id, title), "--only", "--", *paths)
        except GitError as exc:
            if git(folder, "rev-parse", "HEAD").strip() == head:
                git(folder, "apply", "--index", patch)        # forwards again: as it was
            raise GitError(f"The revert commit was refused, so nothing changed: {exc}") from None
    return paths


def _paths(folder: Path, commit: str, run_id: int) -> list[str]:
    """The files the run's commit changed (a rename is both its paths), less the hub's own record."""
    names = git(folder, "diff", "--name-only", "-z", "--no-renames", f"{commit}~1", commit).split(NUL)
    own = {f"runs/{run_id}.md", f"runs/{run_id}-brief.md", *KEEP}
    return [name for name in names if name and name not in own]
