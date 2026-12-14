"""Merge into the hub (M4b, .ai/plans/self-maintenance.md).

Hub Maintenance's work (branch hub/maintenance) goes into the branch the
running hub is on only when Dan presses Merge into the hub and confirms,
and only a commit whose tests passed (app/hub_tests.py). The merged code
must be exactly the tested code: the running branch may have no commit
hub/maintenance lacks, otherwise the merge would make a combination nobody
tested. "Bring in <branch>" merges the running branch into hub/maintenance
first; that new commit then needs its own test run, unless it changed no
files. Commits on the running branch that add no files (the merge commit
the last update left) don't count as missing.

Nothing here merges or restarts on its own. Deleting this file, its routes
and panel leaves Hub Maintenance as it was in M4a.
"""

import os
import subprocess
from pathlib import Path

from app import hub_tests
from app.procs import NO_WINDOW
from app.projects import ProjectError

BRANCH_REF = "refs/heads/hub/maintenance"
MOST_SHOWN = 30


def state(root: Path, results: Path) -> dict:
    """What the panel shows: {"target", "tip" (its commit), "commit", "commits" (one-line
    summaries, newest first), "behind" (the running branch's commits
    hub/maintenance lacks), "tests" (a hub_tests result or None),
    "why_not" (None when Merge may be pressed)}. Raises ProjectError."""
    target = running_branch(root)
    ref = f"refs/heads/{target}"      # never a tag of the same name
    commit = _git(root, "rev-parse", "--verify", BRANCH_REF).strip()
    tip = _git(root, "rev-parse", "--verify", ref).strip()
    commits = _lines(_git(root, "log", f"--max-count={MOST_SHOWN}", "--format=%h %s", f"{ref}..{commit}"))
    behind = _lines(_git(root, "log", f"--max-count={MOST_SHOWN}", "--format=%h %s", f"{commit}..{ref}"))
    if behind and _adds_nothing(root, commit, tip):
        behind = []           # e.g. the merge commit the last update left: no new files
    tests = hub_tests.tested(results, root, commit)
    why_not = None
    if not commits:
        why_not = "Nothing to do: the hub already has every change from Hub Maintenance."
    elif behind:
        why_not = ("The hub's own code has changed since these changes were made. Press "
                   "Get the hub's latest code, then test again.")
    elif tests is None:
        why_not = "These changes aren't tested yet. Press Test the changes first."
    elif not tests["passed"]:
        why_not = f"The tests failed: {tests['summary']}"
    return {"target": target, "tip": tip, "commit": commit, "commits": commits, "behind": behind,
            "tests": tests, "why_not": why_not}


def _adds_nothing(root: Path, commit: str, tip: str) -> bool:
    """True when merging `tip` into `commit` leaves `commit`'s files exactly
    as they are: the running branch has commits hub/maintenance lacks, but
    no changes it lacks, so the tested files are still the whole story."""
    done = _run(root, "merge-tree", "--write-tree", commit, tip)
    lines = _lines(done.stdout)
    if done.returncode == 1:                 # a conflict: there are real changes to bring in
        return False
    if done.returncode != 0 or not lines:
        raise ProjectError(f"git merge-tree failed: {_last_words(done)}")
    return lines[0].strip() == _git(root, "rev-parse", f"{commit}^{{tree}}").strip()


def merge(root: Path, results: Path, commit: str, target: str, tip: str) -> str:
    """Merge `commit` into `target`, the running branch at `tip`: all three
    as Dan confirmed them on the page. Checked again here: the running
    checkout is still on `target` at `tip`, `commit` is still
    hub/maintenance's tip, its tests passed and `target` has nothing it
    lacks. The merge commit is made from the tested commit's own tree
    (`commit-tree`), then `_apply()` moves the checkout and the branch to
    it, only while it is still on `target` at `tip`, never overwriting a
    file in the way. Returns the notice; raises ProjectError."""
    if not (hub_tests.is_sha(commit) and hub_tests.is_sha(tip)):
        raise ProjectError("That isn't a commit.")
    now = state(root, results)
    if (now["target"], now["tip"]) != (target, tip):
        raise ProjectError(f"The running hub has moved (it is on {now['target']} at {now['tip'][:7]}) "
                           "since the page was drawn: look again.")
    if not _is_ancestor(root, commit, BRANCH_REF):
        raise ProjectError("That commit isn't on hub/maintenance.")
    if commit != now["commit"]:
        raise ProjectError("hub/maintenance has moved on since the page was drawn: look again.")
    if now["why_not"]:
        raise ProjectError(now["why_not"])
    if _git_ok(root, "rev-parse", "-q", "--verify", "MERGE_HEAD"):
        raise ProjectError("The hub's checkout is in the middle of another merge: finish or abort it first.")
    message = f"Merge hub/maintenance ({commit[:7]}) into {target}"
    merged = _git(root, "commit-tree", f"{commit}^{{tree}}", "-p", tip, "-p", commit, "-m", message).strip()
    _apply(root, target, tip, merged)
    count = len(now["commits"])
    return (f"Put {count} change{'' if count == 1 else 's'} into the hub. "
            "It restarts now to use them.")


def _apply(root: Path, target: str, tip: str, merged: str) -> None:
    """Move the running checkout from `tip` to `merged`, and `target` with
    it, only while the checkout is on `target` at `tip`:
    1. `read-tree -m -u tip merged` updates the files and index (git's
       index lock keeps a switch from running at the same time; it refuses
       to overwrite a changed or untracked file, but would overwrite an
       ignored one, so `_in_the_way()` first refuses any file the merge
       adds that is already there);
    2. the checkout must still be on `target`, else the files go back;
    3. `update-ref target merged tip` moves the branch only if it is still
       at `tip`, else the files go back.
    What is left is a switch between steps 2 and 3, and the check after
    says so. Raises ProjectError with what the branch holds."""
    head = f"refs/heads/{target}"
    if _symbolic_head(root) != head:
        raise ProjectError(f"The running hub left {target} before the merge, so nothing changed.")
    in_the_way = _in_the_way(root, tip, merged)
    if in_the_way:
        raise ProjectError(f"git refused the merge: files the merge adds are already in the hub's folder "
                           f"(untracked or ignored): {', '.join(in_the_way[:5])}. {target} is unchanged, "
                           "so nothing changed.")
    _run(root, "update-index", "-q", "--refresh")          # stat info only: read-tree compares it
    done = _run(root, "read-tree", "-m", "-u", tip, merged)
    if done.returncode != 0:
        raise ProjectError(f"git refused the merge: {_last_words(done)}. {_where(root, target, tip, merged)}")
    if _symbolic_head(root) != head:
        raise ProjectError(f"The running hub left {target} during the merge. {_put_back(root, tip, merged)}")
    moved = _run(root, "update-ref", "-m", f"hub: merge hub/maintenance into {target}", head, merged, tip)
    if moved.returncode != 0:
        raise ProjectError(f"{target} moved during the merge ({_last_words(moved)}). {_put_back(root, tip, merged)}")
    if _symbolic_head(root) != head or _tip(root, target) != merged:
        raise ProjectError(f"The merge finished, but the checkout changed meanwhile: "
                           f"{_where(root, target, tip, merged)}")


def _in_the_way(root: Path, tip: str, merged: str) -> list[str]:
    """Files the merge adds that already exist in the checkout."""
    added = _git(root, "-c", "core.quotepath=false", "diff", "--name-only", "--no-renames",
                 "--diff-filter=A", tip, merged)
    return [path for path in _lines(added) if os.path.lexists(root / path)]


def _put_back(root: Path, tip: str, merged: str) -> str:
    """Undo step 1 of _apply(): the files and index back from `merged` to `tip`."""
    try:
        back = _run(root, "read-tree", "-m", "-u", merged, tip)
    except ProjectError:
        back = None
    if back is not None and back.returncode == 0:
        return "The files were put back, so nothing changed."
    return "Putting the files back failed: check the hub's checkout (`git status`) before going on."


def _symbolic_head(root: Path) -> str:
    try:
        done = _run(root, "symbolic-ref", "-q", "HEAD")
    except ProjectError:
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def bring_in(folder: Path, root: Path, target: str, tip: str) -> str:
    """Merge `tip`, the running branch `target` as Dan confirmed them on the
    page, into hub/maintenance in Hub Maintenance's worktree. Refused if
    the running hub has moved since, or while a merge is already in
    progress there (its resolutions are never thrown away). A merge that
    fails is aborted only when the merge in progress is this one, and the
    notice says if that didn't work. Returns the notice; raises ProjectError."""
    if not hub_tests.is_sha(tip):
        raise ProjectError("That isn't a commit.")
    if (running_branch(root), _tip(root, target)) != (target, tip):
        raise ProjectError("The running hub has moved since the page was drawn: look again.")
    if _merging(folder):
        raise ProjectError("Hub Maintenance's folder is in the middle of a merge: finish or abort it first.")
    try:
        done = _run(folder, "merge", "--no-edit", "--no-overwrite-ignore",
                    "-m", f"Bring {target} ({tip[:7]}) into hub/maintenance", tip)
        failed = None if done.returncode == 0 else _last_words(done)
    except ProjectError as exc:
        failed = str(exc)
    if failed is None:
        return "Got the hub's latest code. Test the changes again before updating."
    if _merge_head(folder) == tip:          # this merge, not one someone else started
        try:
            aborted = _run(folder, "merge", "--abort").returncode == 0 and not _merging(folder)
        except ProjectError:
            aborted = False
        if not aborted:
            raise ProjectError(f"git couldn't bring in {target} ({failed}), and undoing it failed: "
                               f"run `git merge --abort` in {folder}, or ask for help.")
    elif _merging(folder):
        raise ProjectError(f"git couldn't bring in {target} ({failed}); a merge someone else started "
                           f"is in progress in {folder} and was left alone.")
    raise ProjectError(f"git couldn't bring in {target}, so nothing changed: {failed}")


def _merge_head(folder: Path) -> str:
    try:
        done = _run(folder, "rev-parse", "-q", "--verify", "MERGE_HEAD")
    except ProjectError:
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def _merging(folder: Path) -> bool:
    return _git_ok(folder, "rev-parse", "-q", "--verify", "MERGE_HEAD")


def _tip(root: Path, branch: str) -> str:
    try:
        done = _run(root, "rev-parse", "-q", "--verify", f"refs/heads/{branch}")
    except ProjectError:
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def _where(root: Path, target: str, tip: str, merged: str) -> str:
    """After a merge that failed or timed out: what the branch now holds."""
    now = _tip(root, target)
    if now == tip:
        return f"{target} is unchanged, so nothing changed."
    if now == merged:
        return f"{target} now has the merge."
    return (f"{target} is now at {now[:7] or 'an unknown commit'}: check the hub's checkout "
            "(`git status`) before going on.")


def full_head(root: Path) -> str:
    """The running checkout's commit, in full."""
    return _git(root, "rev-parse", "HEAD").strip()


def short_head(root: Path) -> str:
    """The running checkout's commit, short, as instance.code_version() shows it."""
    return _git(root, "rev-parse", "--short", "HEAD").strip()


def running_branch(root: Path) -> str:
    """The running checkout's branch name, read from its full ref (a tag
    with the same name can't change it)."""
    done = _run(root, "symbolic-ref", "-q", "HEAD")
    ref = done.stdout.strip() if done.returncode == 0 else ""
    if not ref.startswith("refs/heads/"):
        raise ProjectError("The running hub isn't on a branch, so there is nothing to merge into.")
    return ref[len("refs/heads/"):]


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
