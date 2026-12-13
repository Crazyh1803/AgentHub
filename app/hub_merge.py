"""Merge into the hub (M4b, .ai/plans/self-maintenance.md).

Hub Maintenance's work (branch hub/maintenance) goes into the branch the
running hub is on only when Dan presses Merge into the hub and confirms,
and only a commit whose tests passed (app/hub_tests.py). The merged code
must be exactly the tested code: the running branch may have no commit
hub/maintenance lacks, otherwise the merge would make a combination nobody
tested. "Bring in <branch>" merges the running branch into hub/maintenance
first; that new commit then needs its own test run.

Nothing here merges or restarts on its own. Deleting this file, its routes
and panel leaves Hub Maintenance as it was in M4a.
"""

import subprocess
from pathlib import Path

from app import hub_tests
from app.procs import NO_WINDOW
from app.projects import ProjectError

BRANCH_REF = "refs/heads/hub/maintenance"
MOST_SHOWN = 30


def state(root: Path, results: Path) -> dict:
    """What the panel shows: {"target", "commit", "commits" (one-line
    summaries, newest first), "behind" (the running branch's commits
    hub/maintenance lacks), "tests" (a hub_tests result or None),
    "why_not" (None when Merge may be pressed)}. Raises ProjectError."""
    target = running_branch(root)
    ref = f"refs/heads/{target}"      # never a tag of the same name
    commit = _git(root, "rev-parse", "--verify", BRANCH_REF).strip()
    commits = _lines(_git(root, "log", f"--max-count={MOST_SHOWN}", "--format=%h %s", f"{ref}..{commit}"))
    behind = _lines(_git(root, "log", f"--max-count={MOST_SHOWN}", "--format=%h %s", f"{commit}..{ref}"))
    tests = hub_tests.result_for(results, commit)
    why_not = None
    if not commits:
        why_not = f"Nothing to merge: {target} already has everything on hub/maintenance."
    elif behind:
        why_not = (f"{target} has commits hub/maintenance doesn't. Bring in {target} first, "
                   "then run the hub's tests on the result.")
    elif tests is None:
        why_not = (f"hub/maintenance ({commit[:7]}) isn't tested yet: open its latest run and "
                   "press Run the hub's tests.")
    elif not tests["passed"]:
        why_not = f"The hub's tests failed on {commit[:7]}: {tests['summary']}"
    return {"target": target, "commit": commit, "commits": commits, "behind": behind,
            "tests": tests, "why_not": why_not}


def merge(root: Path, results: Path, commit: str) -> str:
    """Merge `commit` (the one Dan confirmed) into the running branch, in
    the running checkout. Checked again here: it is still on hub/maintenance,
    its tests passed and the running branch has nothing it lacks. A merge
    git refuses or that conflicts is undone. Returns the notice; raises
    ProjectError."""
    if not hub_tests.is_sha(commit):
        raise ProjectError("That isn't a commit.")
    now = state(root, results)
    if not _is_ancestor(root, commit, BRANCH_REF):
        raise ProjectError("That commit isn't on hub/maintenance.")
    if commit != now["commit"]:
        raise ProjectError("hub/maintenance has moved on since the page was drawn: look again.")
    if now["why_not"]:
        raise ProjectError(now["why_not"])
    if _git_ok(root, "rev-parse", "-q", "--verify", "MERGE_HEAD"):
        raise ProjectError("The hub's checkout is in the middle of another merge: finish or abort it first.")
    target = now["target"]
    message = f"Merge hub/maintenance ({commit[:7]}) into {target}"
    done = _run(root, "merge", "--no-ff", "--no-edit", "-m", message, commit)
    if done.returncode != 0:
        if _git_ok(root, "rev-parse", "-q", "--verify", "MERGE_HEAD"):
            _run(root, "merge", "--abort")
        raise ProjectError(f"git refused the merge, so nothing changed: {_last_words(done)}")
    count = len(now["commits"])
    return (f"Merged hub/maintenance ({commit[:7]}, {count} commit{'' if count == 1 else 's'}) into "
            f"{target}. The running hub still uses the old code until it restarts.")


def bring_in(folder: Path, root: Path) -> str:
    """Merge the running branch into hub/maintenance, in Hub Maintenance's
    worktree. A conflict is undone. Returns the notice; raises ProjectError."""
    target = running_branch(root)
    done = _run(folder, "merge", "--no-edit", "-m", f"Bring {target} into hub/maintenance", f"refs/heads/{target}")
    if done.returncode != 0:
        if _git_ok(folder, "rev-parse", "-q", "--verify", "MERGE_HEAD"):
            _run(folder, "merge", "--abort")
        raise ProjectError(f"git couldn't bring in {target}, so nothing changed: {_last_words(done)}")
    return (f"Brought {target} into hub/maintenance. Run the hub's tests on it (from its latest run) "
            "before merging.")


def running_branch(root: Path) -> str:
    done = _run(root, "symbolic-ref", "--short", "-q", "HEAD")
    if done.returncode != 0 or not done.stdout.strip():
        raise ProjectError("The running hub isn't on a branch, so there is nothing to merge into.")
    return done.stdout.strip()


def _is_ancestor(root: Path, commit: str, ref: str) -> bool:
    return _run(root, "merge-base", "--is-ancestor", commit, ref).returncode == 0


def _lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.strip()]


def _last_words(done: subprocess.CompletedProcess) -> str:
    lines = _lines(done.stderr) or _lines(done.stdout)
    return " ".join(lines[-3:]) or f"exit {done.returncode}"


def _git_ok(folder: Path, *args: str) -> bool:
    return _run(folder, *args).returncode == 0


def _git(folder: Path, *args: str) -> str:
    done = _run(folder, *args)
    if done.returncode != 0:
        raise ProjectError(f"git {args[0]} failed: {_last_words(done)}")
    return done.stdout


def _run(folder: Path, *args: str) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=120, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ProjectError(f"git {args[0]} didn't finish: {exc}") from exc
