"""Local git for a project's Git panel: branches (GH1), merging into main (GH2).

Runs commit to whichever branch is checked out, so callers must refuse these
actions while the project is busy. Nothing here forces: no `branch -D`, no
`reset` (one exception: `reset --merge` to undo a merge the hub itself
started from a clean tree), no `checkout --` of files. Deleting this module only removes the
Git panel.
"""
import os
import shutil
import subprocess
import time
from pathlib import Path

from app.procs import NO_WINDOW

# A missing login must fail with a message, never wait for a password.
_ENV = {"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"}
# git ends records with this. Split and strip on it alone: str.split() and
# strip() also cut at a non-breaking space, which a branch name may hold.
NEWLINE = chr(10)
TIMEOUT_S = 60     # per git call; network calls (GH3) get their own


class GitError(Exception):
    """A git action the hub refused, or one git itself refused."""


def status(folder: Path) -> dict:
    """What the panel shows: the branch, uncommitted changes, every branch.
    `merged`: every commit of the branch is in the default branch or the
    checked-out one, the same rule delete_branch() uses."""
    _check_root(folder)
    current = _current(folder)
    names = _branches(folder)
    default = default_branch(folder, names)
    # Two queries for every branch at once, not one per branch: a project
    # can have a hundred branches.
    in_default = _contained_in(folder, default)
    in_current = _contained_in(folder, current) if current != default else set()
    return {
        "branch": current,
        "detached_at": None if current else _run(folder, "rev-parse", "--short", "HEAD").strip(),
        "default": default,
        "changes": _changes(folder),
        "branches": [
            {"name": name, "current": name == current, "default": name == default,
             "merged": (name in in_default and name != default)
                       or (name in in_current and name != current),
             # GH2: Merge into main is offered only for work main doesn't have yet.
             "in_default": name in in_default}
            for name in sorted(names, key=lambda n: (n != default, n.lower()))
        ],
    }


def _contained_in(folder: Path, branch: str | None) -> set[str]:
    """Local branches whose every commit is in `branch` (full refs, so a tag
    with the same name can't stand in). Empty for None."""
    if not branch:
        return set()
    # An unborn branch (no commit yet, after `switch --orphan`) or one gone
    # meanwhile contains nothing: for-each-ref lists no such ref, while a real
    # git failure still raises. The commit found is what --merged gets, so a
    # rename meanwhile can't fail the query.
    ref = f"refs/heads/{branch}"
    rows = _run(folder, "for-each-ref", "--format=%(refname)%00%(objectname)", ref).split(NEWLINE)
    commit = next((row.split(chr(0))[1] for row in rows if row.split(chr(0))[0] == ref), None)
    if commit is None:
        return set()
    refs = _run(folder, "for-each-ref", f"--merged={commit}", "--format=%(refname)",
                "refs/heads").split(NEWLINE)
    return {ref.removeprefix("refs/heads/") for ref in refs if ref}


def default_branch(folder: Path, names: list[str] | None = None) -> str | None:
    """The remote's default branch if git knows it and it exists here too,
    else main, else master. Always a local branch, or None."""
    if names is None:
        names = _branches(folder)
    head = _try(folder, "symbolic-ref", "refs/remotes/origin/HEAD")
    remote_default = head.removeprefix("refs/remotes/origin/") if head else None
    for name in (remote_default, "main", "master"):
        if name and name in names:
            return name
    return None


def create_branch(folder: Path, name: str) -> None:
    """A new branch from the current commit, checked out. Uncommitted
    changes come along with it, so nothing is lost."""
    _check_root(folder)
    name = check_name(folder, name)
    if name in _branches(folder):
        raise GitError(f"A branch named '{name}' already exists.")
    _run(folder, "switch", "-c", name)


def switch_branch(folder: Path, name: str, save_first: bool = False,
                  expected_from: str | None = None) -> None:
    """Check out another branch. With uncommitted changes this refuses,
    unless `save_first`: then they are committed on the current branch
    (never on a detached HEAD, where the commit would be left behind).
    A save needs `expected_from`, the branch the user confirmed saving on;
    it is checked again under git's index lock, so a checkout made from a
    terminal meanwhile can't put the commit on another branch."""
    _check_root(folder)
    if name not in _branches(folder):
        raise GitError(f"There is no branch named '{name}'.")
    unfinished = _unfinished(folder)
    if unfinished:
        raise GitError(f"A {unfinished} is not finished in this folder. Finish or abort it "
                       "in a terminal first; the hub won't commit half-resolved files.")
    if _changes(folder):
        if not save_first:
            raise GitError("There are uncommitted changes. Save them first, then switch.")
        if expected_from is None:
            raise GitError("Say which branch the changes are saved on.")
        _save(folder, f"hub: save before switching to {name}", expected_from)
    # Never replace an ignored file (a local .env...) that the other branch tracks.
    _run(folder, "switch", "--no-overwrite-ignore", name)


class MergeConflict(GitError):
    """The merge stopped on conflicts; it was undone. `files` lists them."""

    def __init__(self, message: str, files: list[str]):
        super().__init__(message)
        self.files = files


def merge_into_default(folder: Path, name: str) -> str:
    """Merge branch `name` into the default branch (GH2) and return the
    default's name. Needs a clean tree: the hub never mixes uncommitted work
    into a merge. Checks out the default branch, then `git merge --no-ff`,
    so the merge is one commit that can be reverted. It stays on the
    default branch afterwards.

    If the merge stops (conflicts, a hook refused it...), it is undone with
    `git merge --abort`, the branch that was checked out before is checked
    out again, and the error lists the conflicting files (MergeConflict).
    Conflicts are never resolved by the hub."""
    _check_root(folder)
    default = default_branch(folder)
    if default is None:
        raise GitError("This project has no main or master branch to merge into.")
    if name == default:
        raise GitError(f"'{name}' is the default branch; pick a branch to merge into it.")
    if name not in _branches(folder):
        raise GitError(f"There is no branch named '{name}'.")
    unfinished = _unfinished(folder)
    if unfinished:
        raise GitError(f"A {unfinished} is not finished in this folder. Finish or abort it "
                       "in a terminal first.")
    if _changes(folder):
        raise GitError("There are uncommitted changes. Commit them, or save them with a "
                       "branch switch, before merging.")
    source = f"refs/heads/{name}"
    target = f"refs/heads/{default}"
    if _try(folder, "merge-base", "--is-ancestor", source, target) is not None:
        raise GitError(f"'{name}' is already merged into {default}; nothing to merge.")
    original = _current(folder)
    original_commit = _run(folder, "rev-parse", "--verify", "HEAD").rstrip(NEWLINE)
    tip_before = _run(folder, "rev-parse", "--verify", target).rstrip(NEWLINE)
    source_commit = _run(folder, "rev-parse", "--verify", source).rstrip(NEWLINE)
    # Ignored files (a local .env) are never overwritten, here or below. The
    # merge's own --no-overwrite-ignore isn't enough: the ort strategy still
    # replaces them (git 2.55), so the hub checks first.
    _refuse_ignored_in_the_way(folder, name, tip_before, source_commit)
    if original != default:
        try:
            _run(folder, "switch", "--no-overwrite-ignore", default)
        except GitError as exc:
            # A post-checkout hook can fail after the switch happened.
            if not _go_back(folder, original, original_commit):
                raise GitError(f"{exc} The hub could not go back to "
                               f"{original or 'the commit you were on'}; you are on "
                               f"{_where(folder)}.")
            raise
        # Again after the checkout: a post-checkout hook may have made an
        # ignored file, or changed tracked ones. The tree must be clean right
        # before the merge, so undoing a stopped merge only undoes its own work.
        try:
            if _changes(folder):
                raise GitError(f"Checking out {default} changed files (a post-checkout hook?), "
                               "so the hub did not merge.")
            _refuse_ignored_in_the_way(folder, name, tip_before, source_commit)
        except GitError as exc:
            if not _go_back(folder, original, original_commit):
                raise GitError(f"{exc} The hub could not go back to "
                               f"{original or 'the commit you were on'}; you are on "
                               f"{_where(folder)}.")
            raise
    try:
        _run(folder, "merge", "--no-ff", "--no-edit", "--no-overwrite-ignore",
             "-m", f"hub: merge {name} into {default}", source_commit,
             env={"GIT_MERGE_AUTOEDIT": "no"})
    except GitError as exc:
        _merge_failed(folder, exc, name, default, target, tip_before, source_commit,
                      original, original_commit)
    return default


def fast_forward(folder: Path, commit: str, label: str) -> None:
    """Move the checked-out branch forward to `commit` (GH3 pull). Only a
    fast-forward: git itself refuses if a local change would be overwritten,
    and the hub refuses if an ignored local file would be."""
    _check_root(folder)
    branch = _current(folder)
    if branch is None:
        raise GitError("Not on a branch; switch to one first.")
    unfinished = _unfinished(folder)
    if unfinished:
        raise GitError(f"A {unfinished} is not finished in this folder. Finish or abort it "
                       "in a terminal first.")
    head = _run(folder, "rev-parse", "--verify", "HEAD").rstrip(NEWLINE)
    if _try(folder, "merge-base", "--is-ancestor", head, commit) is None:
        raise GitError(f"{label} is not ahead of {branch}, so it can't be a fast-forward.")
    _refuse_ignored_in_the_way(folder, label, head, commit)
    _run(folder, "merge", "--ff-only", "--no-overwrite-ignore", commit)


def merge_commit(folder: Path, commit: str, label: str) -> str:
    """Merge `commit` (called `label` in messages) into the checked-out
    branch, for GitHub changes this branch doesn't have (GH3). The same
    care as merge_into_default(): a clean tree, ignored files left alone,
    a stopped merge undone with its conflicting files listed. Returns the branch."""
    _check_root(folder)
    branch = _current(folder)
    if branch is None:
        raise GitError("Not on a branch; switch to one first.")
    unfinished = _unfinished(folder)
    if unfinished:
        raise GitError(f"A {unfinished} is not finished in this folder. Finish or abort it "
                       "in a terminal first.")
    if _changes(folder):
        raise GitError("There are uncommitted changes. Commit them, or save them with a "
                       "branch switch, before merging.")
    target = f"refs/heads/{branch}"
    tip_before = _run(folder, "rev-parse", "--verify", target).rstrip(NEWLINE)
    if _try(folder, "merge-base", "--is-ancestor", commit, tip_before) is not None:
        raise GitError(f"{branch} already has everything in {label}; nothing to merge.")
    _refuse_ignored_in_the_way(folder, label, tip_before, commit)
    try:
        _run(folder, "merge", "--no-edit", "--no-overwrite-ignore",
             "-m", f"hub: merge {label} into {branch}", commit,
             env={"GIT_MERGE_AUTOEDIT": "no"})
    except GitError as exc:
        _merge_failed(folder, exc, label, branch, target, tip_before, commit, branch, tip_before)
    return branch


def run(folder: Path, *args: str, timeout: int = TIMEOUT_S, env: dict | None = None) -> str:
    """git's output (for app/github.py, app/revert.py); GitError if it failed."""
    return _run(folder, *args, timeout=timeout, env=env)


def current_branch(folder: Path) -> str | None:
    return _current(folder)


def check_root(folder: Path) -> None:
    _check_root(folder)


def _refuse_ignored_in_the_way(folder: Path, name: str, tip: str, source_commit: str) -> None:
    in_the_way = _ignored_in_the_way(folder, tip, source_commit)
    if in_the_way:
        raise GitError(f"Merging '{name}' would replace ignored local file(s) "
                       f"{', '.join(in_the_way[:5])}. Move them aside first.")


def _ignored_in_the_way(folder: Path, tip: str, source_commit: str) -> list[str]:
    """Ignored files on disk where the merge would write: a path the branch
    added or changed since it left `tip`'s line (deletions write nothing),
    the same path, a folder above it (an incoming file `local` replaces the
    folder `local/` and what is in it) or below it (an incoming `local/x`
    needs `local` to be a folder)."""
    base = _run(folder, "merge-base", tip, source_commit).rstrip(NEWLINE)
    nul = chr(0)
    written = [path for path in _run(
        folder, "-c", "core.quotepath=false", "diff", "--name-only", "--no-renames",
        "--diff-filter=d", "-z", base, source_commit).split(nul) if path]
    ignored = [path for path in _run(
        folder, "-c", "core.quotepath=false", "ls-files", "-z", "--others", "--ignored",
        "--exclude-standard").split(nul) if path]

    def overlaps(local: str) -> bool:
        return any(local == path or local.startswith(path + "/") or path.startswith(local + "/")
                   for path in written)
    return sorted(path for path in ignored if overlaps(path))


def _at(folder: Path, original: str | None, original_commit: str) -> bool:
    branch = _try(folder, "branch", "--show-current")
    if original:
        return branch == original
    return branch == "" and _try(folder, "rev-parse", "--verify", "HEAD") == original_commit


def _where(folder: Path) -> str:
    """The checkout as words: a branch name, or the detached commit."""
    branch = _try(folder, "branch", "--show-current")
    if branch is None:
        return "a checkout git could not report (run `git status`)"
    if branch:
        return branch
    return f"commit {(_try(folder, 'rev-parse', '--short', 'HEAD') or '?')} (no branch)"


def _go_back(folder: Path, original: str | None, original_commit: str) -> bool:
    """Check out the branch (or detached commit) the user was on. True if
    that is where the checkout is afterwards, judged by HEAD itself: a
    post-checkout hook can fail after a switch that worked. Already there
    (the first switch failed before moving HEAD): no switch, so no hook runs."""
    if _at(folder, original, original_commit):
        return True
    if original:
        _try(folder, "switch", "--no-overwrite-ignore", original)
        return _try(folder, "branch", "--show-current") == original
    _try(folder, "switch", "--no-overwrite-ignore", "--detach", original_commit)
    return (_try(folder, "branch", "--show-current") == ""
            and _try(folder, "rev-parse", "--verify", "HEAD") == original_commit)


def _merge_failed(folder: Path, exc: GitError, name: str, default: str, target: str,
                  tip_before: str, source_commit: str, original: str | None,
                  original_commit: str) -> None:
    """After `git merge` reported an error: undo it, check it really is
    undone, go back to where the user was, and raise what actually happened."""
    tip = _try(folder, "rev-parse", "--verify", target)
    if tip != tip_before:
        parents = (_try(folder, "rev-list", "--parents", "-n", "1", target) or "").split(" ")[1:]
        if parents == [tip_before, source_commit]:
            # The merge commit landed and something after it failed (a hook).
            raise GitError(f"'{name}' was merged into {default}, but git then reported: {exc}")
        raise GitError(f"The merge of '{name}' stopped ({exc}) and {default} is not where it "
                       f"was ({tip_before[:12]}); check `git log` in a terminal.")
    files = _conflicted(folder)
    if _merging(folder):
        _try(folder, "merge", "--abort")
    elif _changes(folder):
        # Stopped before MERGE_HEAD was written (a pre-merge-commit hook ran
        # out of time) with the merged result staged. The tree was clean
        # before the merge, so everything changed is the merge's own:
        # `reset --merge` is git's way to undo exactly that.
        _try(folder, "reset", "-q", "--merge")
    if _merging(folder) or _conflicted(folder) or _changes(folder):
        raise GitError(f"The merge of '{name}' stopped ({exc}) and the hub could not undo it; "
                       f"{default} has the half-done merge. Run `git merge --abort` (or "
                       "`git reset --merge`) in a terminal.")
    back = ""
    if original != default:
        if not _go_back(folder, original, original_commit):
            back = (f" The hub could not go back to {original or 'the commit you were on'}; "
                    f"you are on {_where(folder)}.")
    if files:
        raise MergeConflict(f"Merging '{name}' into {default} hit conflicts in "
                            f"{len(files)} file(s), so the hub undid the merge.{back}", files)
    raise GitError(f"The merge of '{name}' into {default} stopped and was undone: {exc}{back}")


def _conflicted(folder: Path) -> list[str]:
    """Paths with unresolved conflicts (NUL-separated, so no name is misread)."""
    out = _try(folder, "-c", "core.quotepath=false", "diff", "--name-only", "--diff-filter=U", "-z")
    return [path for path in (out or "").split(chr(0)) if path]


def _merging(folder: Path) -> bool:
    return (folder / _run(folder, "rev-parse", "--git-path", "MERGE_HEAD").rstrip(NEWLINE)).exists()


def _changes(folder: Path) -> int:
    """Files with uncommitted changes, untracked ones included one by one
    whatever the repo's status.showUntrackedFiles says. NUL-separated, so no
    name is misread; a rename's record carries its old path as an extra one."""
    records = _run(folder, "status", "--porcelain=v1", "-z", "--untracked-files=all").split(chr(0))
    count, skip = 0, False
    for record in records:
        if skip or not record:
            skip = False
            continue
        count += 1
        skip = record[0] in "RC"
    return count


def unfinished(folder: Path) -> str | None:
    """For app/revert.py: the git operation left half done here, or None."""
    return _unfinished(folder)


def _unfinished(folder: Path) -> str | None:
    """The git operation left half done here (a merge with conflicts...), or None."""
    markers = {"MERGE_HEAD": "merge", "CHERRY_PICK_HEAD": "cherry-pick", "REVERT_HEAD": "revert",
               "rebase-merge": "rebase", "rebase-apply": "rebase or am", "BISECT_LOG": "bisect",
               # a multi-commit cherry-pick or revert still has steps to go,
               # even after a hand-made commit removed CHERRY_PICK_HEAD
               "sequencer/todo": "cherry-pick or revert sequence"}
    for marker, label in markers.items():
        if (folder / _run(folder, "rev-parse", "--git-path", marker).rstrip(NEWLINE)).exists():
            return label
    if _run(folder, "ls-files", "--unmerged").strip():
        return "conflict resolution"
    return None


def delete_branch(folder: Path, name: str) -> None:
    """Delete a local branch whose every commit is already in the default
    branch or the checked-out one. Never the current or default branch, an
    alias (symbolic ref), or one another worktree has checked out, is
    rebasing or is bisecting.

    The deletion is one ref transaction: the branch is deleted only if it
    still points at the commit that was checked AND the branch that contains
    it still points where it did, so neither moving meanwhile loses work."""
    _check_root(folder)
    current = _current(folder)
    default = default_branch(folder)
    ref = f"refs/heads/{name}"
    if name == current:
        raise GitError(f"'{name}' is checked out. Switch to another branch first.")
    if name == default:
        raise GitError(f"'{name}' is the default branch; the hub does not delete it.")
    if name not in _branches(folder):
        raise GitError(f"There is no branch named '{name}'.")
    target = _try(folder, "symbolic-ref", "-q", ref)
    if target is not None:
        raise GitError(f"'{name}' is another name for {target}; the hub leaves aliases alone.")
    commit = _run(folder, "rev-parse", "--verify", f"{ref}^{{commit}}").rstrip(NEWLINE)
    container = _container(folder, commit, name, default, current)
    if container is None:
        raise GitError(f"'{name}' is not fully merged into {default or 'another branch'}; "
                       "the hub only deletes merged branches.")
    # Checked last, just before deleting, so the window for a change is as
    # small as git allows (no lock covers "in use by a worktree").
    use = _in_use(folder, name)
    if use:
        raise GitError(f"'{name}' is {use} in another worktree; the hub leaves it.")
    container_ref, container_commit = container
    # NUL-separated (-z): Windows text mode would turn newlines into CRLF.
    # All lines are applied as one transaction; no-deref: never the target.
    nul = chr(0)
    transaction = (f"verify {container_ref}{nul}{container_commit}{nul}"
                   f"option no-deref{nul}"
                   f"delete {ref}{nul}{commit}{nul}")
    try:
        _run(folder, "update-ref", "-z", "--stdin", stdin=transaction)
    except GitError:
        raise GitError(f"'{name}' or the branch holding its work changed while it was being "
                       "deleted, so the hub kept it.")
    # Its settings (upstream...) go too, as `git branch -D` does, so a new
    # branch with the same name doesn't inherit them. Whether it has any is
    # read from the key list, not from git's (translated) error text.
    # A key is <section>.<key>; its section is everything before the last dot,
    # so branch.done.extra.remote belongs to branch "done.extra", not "done".
    section = f"branch.{name}"
    try:
        keys = _run(folder, "config", "--local", "--list", "--name-only").split(NEWLINE)
        if not any(key.rpartition(".")[0] == section for key in keys):
            return
        _run(folder, "config", "--local", "--remove-section", section)
    except GitError as exc:
        raise GitError(f"'{name}' was deleted, but its settings (upstream...) could not be checked or "
                       f"removed ({exc}). Remove them from the project's .git/config before "
                       "making a branch with that name again.")


def _in_use(folder: Path, name: str) -> str | None:
    """How a worktree of this repository uses branch `name` ("checked out",
    "being rebased", "being bisected"), or None. Checkouts come from
    `git worktree list`, which reads HEAD through git's ref store (files or
    reftable). A rebase or bisect shows there as a detached HEAD, so those
    come from each worktree's own git folder, plain files in both stores."""
    ref = f"refs/heads/{name}"
    if f"branch {ref}" in _run(folder, "worktree", "list", "--porcelain").split(NEWLINE):
        return "checked out"
    common = folder / _run(folder, "rev-parse", "--git-common-dir").rstrip(NEWLINE)
    linked = common / "worktrees"
    git_dirs = [common, *(sorted(p for p in linked.iterdir() if p.is_dir()) if linked.is_dir() else [])]
    for git_dir in git_dirs:
        if ref in (_read(git_dir / "rebase-merge" / "head-name"),
                   _read(git_dir / "rebase-apply" / "head-name")):
            return "being rebased"
        if _read(git_dir / "BISECT_START") in (name, ref):
            return "being bisected"
    return None


def _read(path: Path) -> str | None:
    """A small git state file's text without its line end, or None."""
    try:
        return path.read_text(encoding="utf-8").rstrip(NEWLINE)
    except OSError:
        return None


def _container(folder: Path, commit: str, name: str, default: str | None,
               current: str | None) -> tuple[str, str] | None:
    """(ref, its commit) of the default or checked-out branch that contains
    every commit up to `commit` (branch `name`), or None. Full refs and the
    container's exact commit, so a tag can't stand in and a later move of
    that branch is caught by the delete transaction."""
    for branch in (default, current):
        if not branch or branch == name:
            continue
        ref = f"refs/heads/{branch}"
        tip = _try(folder, "rev-parse", "--verify", f"{ref}^{{commit}}")
        if tip and _try(folder, "merge-base", "--is-ancestor", commit, tip) is not None:
            return ref, tip
    return None


def _save(folder: Path, message: str, branch: str) -> None:
    """Commit everything on `branch` (commit_locked)."""
    commit_locked(folder, message, branch, lambda env: _run(folder, "add", "-A", env=env),
                  "Nothing the hub can save here: the changes are inside a submodule "
                  "(or only in files git can't stage). Commit them there first.")


def commit_locked(folder: Path, message: str, branch: str, stage, empty: str,
                  tip: str | None = None, after=None) -> str:
    """Commit what `stage(env)` stages on `branch` with git's plumbing, as
    `git stash` does, so the hub knows exactly which commit it made and no
    commit hook runs in between (also app/revert.py):

    1. take git's own lock on the index (`index.lock`); no other program
       can stage meanwhile, and a checkout needs that lock too;
    2. check the checkout is still `branch`, at `tip` if given;
    3. `stage(env)` in a private copy of the index (GIT_INDEX_FILE),
       `write-tree` (`empty`: the error if that changes nothing),
       `commit-tree` on the current tip;
    4. move the branch with `update-ref <new> <old tip>`, which refuses if
       the branch moved meanwhile;
    5. `after(commit)`, if given (still under the lock); then write the
       private index into the lock file and rename it over the index.

    Any failure before step 4 drops the lock with the index untouched.
    Returns the commit."""
    index = folder / _run(folder, "rev-parse", "--git-path", "index").rstrip(NEWLINE)
    lock = index.with_name(index.name + ".lock")
    private = index.with_name("hub-save-index")
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise GitError("Another git program is using this repository (index.lock exists). "
                       "Try again when it has finished.")
    except OSError as exc:
        raise GitError(f"Could not lock git's index: {exc}")
    committed = published = False
    try:
        os.close(descriptor)
        current = _current(folder)
        if current != branch:
            raise GitError(f"The branch changed to '{current or 'no branch'}' since the panel "
                           "was drawn; nothing was saved. Look again, then retry.")
        if index.exists():
            shutil.copyfile(index, private)
        env = {"GIT_INDEX_FILE": str(private)}
        ref = f"refs/heads/{branch}"
        before = _try(folder, "rev-parse", "--verify", f"{ref}^{{commit}}")
        if tip is not None and before != tip:
            raise GitError(f"'{branch}' moved since the page was drawn; nothing changed. Look again, then retry.")
        stage(env)
        tree = _run(folder, "write-tree", env=env).rstrip(NEWLINE)
        if before and tree == _try(folder, "rev-parse", "--verify", f"{before}^{{tree}}"):
            raise GitError(empty)
        parents = ["-p", before] if before else []
        # Signed like `git commit` would sign it; commit-tree doesn't read the setting.
        sign = ["-S"] if _signs_commits(folder) else []
        commit = _run(folder, "commit-tree", *sign, tree, *parents, "-m", message).rstrip(NEWLINE)
        try:
            # "" as the old value: the branch must not exist yet (no commits).
            _run(folder, "update-ref", "-m", f"hub: {message}", ref, commit, before or "")
        except GitError as exc:
            # A reference-transaction hook can fail after the ref moved: the
            # exact commit id tells whether it did.
            now = _try(folder, "rev-parse", "--verify", ref)
            if now is None:
                raise GitError(f"git reported an error moving '{branch}' ({exc}) and the hub "
                               f"could not check whether it moved. The save would be commit "
                               f"{commit[:12]}. If '{branch}' is checked out at that commit, "
                               "`git reset` in a terminal brings the index in line; it also "
                               "unstages anything you staged since, so check `git status` first.")
            if now != commit:
                raise GitError(f"'{branch}' moved while the hub was saving, or git refused to "
                               f"move it ({exc}), so nothing was saved. Look again, then retry.")
        committed = True
        late = None
        if after is not None:
            try:
                after(commit)
            except GitError as exc:
                late = exc
        shutil.copyfile(private, lock)
        _publish(lock, index)
        published = True
        if late is not None:
            raise late
        return commit
    except OSError as exc:
        if committed:
            raise GitError(f"The changes were committed, but git's index could not be updated "
                           f"({exc}), so git status will look wrong. Run `git reset` in a "
                           "terminal to bring it in line; no files change.")
        raise GitError(f"Could not stage the save: {exc}")
    finally:
        try:
            private.unlink(missing_ok=True)
        except OSError:
            pass                # a stray temp file is harmless; a stuck lock is not
        finally:
            if not published:
                lock.unlink(missing_ok=True)


def _signs_commits(folder: Path) -> bool:
    """commit.gpgSign as `git commit` reads it: unset is False; a value git
    can't read as true/false is an error, never a silent unsigned commit."""
    names = _run(folder, "config", "--list", "--name-only").lower().split(NEWLINE)
    if "commit.gpgsign" not in names:
        return False
    return _run(folder, "config", "--type=bool", "--get", "commit.gpgSign").rstrip(NEWLINE) == "true"


def _publish(lock: Path, index: Path) -> None:
    """Rename the lock over the index. Windows refuses while another program
    has the index open for a moment, so try a few times."""
    for attempt in range(10):
        try:
            os.replace(lock, index)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.1)


def _current(folder: Path) -> str | None:
    return _run(folder, "branch", "--show-current").rstrip(NEWLINE) or None


def _check_root(folder: Path) -> None:
    """The folder must be its own repository's top level. Otherwise git
    would find an enclosing repository (a project that lost its .git inside
    another repo) and the panel would act on that one."""
    top = _run(folder, "rev-parse", "--show-toplevel").rstrip(NEWLINE)
    if Path(top).resolve() != folder.resolve():
        raise GitError(f"{folder} is not the top of its own git repository (git found {top}); "
                       "the hub leaves it alone.")


def check_name(folder: Path, name: str) -> str:
    """The cleaned name, or GitError if git would not accept it as a branch."""
    name = name.strip()
    if not name or name.startswith("-"):
        raise GitError("Give the branch a name, e.g. feature/menu.")
    if _try(folder, "check-ref-format", "--branch", name) is None:
        raise GitError(f"'{name}' is not a valid branch name (no spaces, '..', '~', '^', ':' or '?').")
    return name


def _branches(folder: Path) -> list[str]:
    """Local branch names. Full refnames, since the short form of a branch
    that shares its name with a tag is "heads/<name>"."""
    # One per line; split on newlines only, since a name may hold other
    # whitespace (a non-breaking space) but never a newline.
    refs = _run(folder, "for-each-ref", "--format=%(refname)", "refs/heads").split(NEWLINE)
    return [ref.removeprefix("refs/heads/") for ref in refs if ref]


def _try(folder: Path, *args: str, env: dict | None = None) -> str | None:
    """git's output, or None if it failed."""
    try:
        return _run(folder, *args, env=env).rstrip(NEWLINE)
    except GitError:
        return None


def _run(folder: Path, *args: str, env: dict | None = None, stdin: str | None = None,
         timeout: int = TIMEOUT_S) -> str:
    git = shutil.which("git")
    if git is None:
        raise GitError("git was not found on PATH.")
    try:
        result = subprocess.run(
            [git, *args], cwd=folder, capture_output=True, text=True, encoding="utf-8", input=stdin,
            errors="replace", shell=False, env={**os.environ, **_ENV, **(env or {})}, timeout=timeout,
            creationflags=NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        raise GitError(f"git {args[0]} took over {timeout} seconds and was stopped.")
    except OSError as exc:      # the folder is gone, or git can't start
        raise GitError(f"git {args[0]} could not run in {folder}: {exc}")
    if result.returncode != 0:
        message = (result.stderr or result.stdout).strip()
        raise GitError(message or f"git {args[0]} failed.")
    return result.stdout
