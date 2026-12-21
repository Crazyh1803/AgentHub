"""Revert a run (RV24, Dan 2026-12-21): a new commit that undoes the files
one run changed, beside Accept and Ask for changes on its page.

A run's work is one commit, `hub: run N - title`, right after its snapshot
(app/runs.py). Reverting applies that commit's diff backwards to the files
the run changed, leaving the hub's own record of it (runs/N.md) and
STATE.md as they are. Nothing is forced, as in app/gitops.py: the patch
applies whole or not at all, so if later work changed the same lines,
nothing changes and Dan is told to do it by hand.

The commit is made as the Git panel's saves are (gitops.commit_locked):
under git's index lock, in a private index, on the branch and tip the page
showed, moved by compare-and-swap; only then are the files themselves
updated, and only if they are still as committed. Paths are literal (never
git pathspec patterns), renames are two paths, and a run that changed a
submodule is not reverted. Callers claim the project first (no run commits
meanwhile). Deleting this module only removes the Revert button.
"""

import tempfile
from pathlib import Path

from app.gitops import GitError, check_root, commit_locked, current_branch, run, unfinished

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
    if any(line.split()[1:2] == ["160000"] or line.split()[:1] == [":160000"]
           for line in git(folder, "diff", "--raw", "--no-renames", "--no-abbrev", f"{commit}~1", commit).splitlines()):
        return "It changed a submodule, which the hub doesn't revert. Revert it by hand."
    if current_branch(folder) is None:
        return "No branch is checked out."
    half = unfinished(folder)
    if half:
        return f"A {half} is unfinished in this project. Finish or abort it first."
    if git(folder, "status", "--porcelain").strip():
        return "The project has uncommitted changes. Commit or undo them first (Git tab)."
    return None


def where(folder: Path) -> tuple[str | None, str]:
    """The branch checked out and its tip: what the page shows, and sends back."""
    return current_branch(folder), git(folder, "rev-parse", "HEAD").strip()


def revert(folder: Path, run_id: int, title: str, branch: str, tip: str) -> list[str]:
    """Undo the run's files in one new commit on `branch`, which must still
    be at `tip`; the files reverted. GitError, with nothing changed, if it
    can't be done cleanly."""
    reason = why_not(folder, run_id)
    if reason:
        raise GitError(reason)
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

        def stage(env: dict) -> None:            # the private index only: no file is touched yet
            run(folder, "apply", "--cached", "-R", patch, env=env)

        def files(_commit: str) -> None:         # committed: now the files, if still as they were
            try:
                git(folder, "apply", "-R", patch)
            except GitError:
                raise GitError("The revert was committed, but a file changed meanwhile, so the files "
                               "weren't updated. Look at git status in the Git tab.") from None

        commit_locked(folder, revert_message(run_id, title), branch, stage,
                      "Reverting changes nothing here.", tip=tip, after=files)
    return paths


def _paths(folder: Path, commit: str, run_id: int) -> list[str]:
    """The files the run's commit changed (a rename is both its paths), less the hub's own record."""
    names = git(folder, "diff", "--name-only", "-z", "--no-renames", f"{commit}~1", commit).split(NUL)
    own = {f"runs/{run_id}.md", f"runs/{run_id}-brief.md", *KEEP}
    return [name for name in names if name and name not in own]
