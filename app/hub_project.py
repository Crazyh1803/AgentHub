"""Hub Maintenance (M3, Dan 2026-12-11, .ai/plans/self-maintenance.md).

The standing project of type `hub` (types/hub.yaml) is the hub's own code.
Its folder is a git worktree of the hub repo on branch `hub/maintenance`,
never the running copy, so an agent there can't break the hub in use.

The hub's records of the project (project.yaml, runs/, notes/ ...) live in
that worktree but must never enter the hub's history. They are ignored
through the worktree's own exclude file: `extensions.worktreeConfig` lets
the worktree set `core.excludesFile` to a file in its private git folder,
so the hub's .gitignore and its other checkouts are unchanged.

Deleting this file, types/hub.yaml and its call in main.py removes the
project type.
"""

import os
import subprocess
from pathlib import Path

from app.procs import NO_WINDOW
from app.projects import ProjectError
from app.runs import BRANCH_KEY, NEVER_COMMIT_KEY
from app.settings import ROOT

TYPE = "hub"
BRANCH = "hub/maintenance"
EXCLUDE_NAME = "hub-exclude"        # in the worktree's private git folder
# The hub's records of the project: never hub code (projects.ALWAYS_FOLDERS,
# create/import_project's files, state.FILE).
HUB_FILES = ("/project.yaml", "/decisions.md", "/STATE.md", "/notes/", "/assets/", "/runs/")
HUB_ROOT = ROOT                     # the hub's own repo (tests point this elsewhere)
# The same paths, as git pathspecs runs unstage before every commit here
# (runs.NEVER_COMMIT_KEY), whatever an ignore file says: a "!runs/" an agent
# writes into the hub's .gitignore beats the excludes file, never this.
NEVER_COMMIT = tuple(path.strip("/") for path in HUB_FILES)
BRANCH_LOCKED = (f"Hub Maintenance stays on {BRANCH} and shares the hub's own remotes: its "
                 "branches and remotes are handled by the hub (Merge into the hub, M4), not the Git panel.")


def prepare(folder: Path, root: Path | None = None) -> None:
    """Make `folder` a worktree of the hub repo on BRANCH, with the hub's
    files excluded, before it is added as a project. Idempotent: a folder
    that is already that worktree only gets its excludes checked.
    Raises ProjectError (the hub still starts)."""
    root = HUB_ROOT if root is None else root
    top = _git(root, "rev-parse", "--show-toplevel", check=False)
    if not top or Path(top).resolve() != root.resolve():       # not a repo, or inside another one
        raise ProjectError(f"the hub's folder {root} is not a git repo, so it has no code to maintain here")
    if folder.exists():
        if not _is_worktree_of(folder, root):
            raise ProjectError(f"{folder} exists and is not the hub's own {BRANCH} worktree: move it away")
    else:
        branch_exists = _git(root, "rev-parse", "--verify", "--quiet", f"refs/heads/{BRANCH}", check=False)
        args = ["worktree", "add", str(folder), BRANCH] if branch_exists else \
               ["worktree", "add", "-b", BRANCH, str(folder), "HEAD"]
        _git(root, *args)
    exclude(folder)


def exclude(folder: Path) -> None:
    """Ignore HUB_FILES in this worktree only. `core.excludesFile` replaces
    the excludes file it would inherit (the repo's own setting, the user's
    global one, or git's default), so those rules (an ignored .env, say)
    are copied in first, as they are now."""
    _git(folder, "config", "extensions.worktreeConfig", "true")
    private = Path(_git(folder, "rev-parse", "--absolute-git-dir"))
    excludes = private / EXCLUDE_NAME
    try:
        kept = _inherited_excludes(folder, excludes)
        # The hub's rules last: a copied "!" rule never takes them back.
        excludes.write_text(kept + "# The hub's records of Hub Maintenance (app/hub_project.py)\n"
                            + "\n".join(HUB_FILES) + "\n", encoding="utf-8")
    except OSError as exc:
        raise ProjectError(f"the excludes file {excludes} could not be written: {exc}") from None
    _git(folder, "config", "--worktree", "core.excludesFile", excludes.as_posix())
    _git(folder, "config", "--worktree", NEVER_COMMIT_KEY, " ".join(NEVER_COMMIT))
    _git(folder, "config", "--worktree", BRANCH_KEY, BRANCH)


def why_not(folder: Path, root: Path | None = None) -> str | None:
    """Why runs mustn't start in this Hub Maintenance folder (it is no
    longer the hub's own worktree on BRANCH), or None if they may."""
    root = HUB_ROOT if root is None else root
    if not folder.is_dir():
        return f"Hub Maintenance's folder {folder} is gone."
    if not _is_worktree_of(folder, root):
        return (f"Hub Maintenance's folder {folder} is no longer the hub's own {BRANCH} worktree "
                f"(switched branch, or replaced). Put it back on {BRANCH} first.")
    return None


def _inherited_excludes(folder: Path, ours: Path) -> str:
    """The rules of the excludes file this worktree would use without ours:
    the repo's own `core.excludesFile`, else the user's global one, else
    the system's, else git's default file. "" if there are none."""
    named = (_git(folder, "config", "--local", "--path", "--get", "core.excludesFile", check=False)
             or _git(folder, "config", "--global", "--path", "--get", "core.excludesFile", check=False)
             or _git(folder, "config", "--system", "--path", "--get", "core.excludesFile", check=False))
    if named:
        path = Path(named).expanduser()
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
        path = Path(base) / "git" / "ignore"
    if not path.is_file() or path.resolve() == ours.resolve():
        return ""
    return f"# Kept from {path.as_posix()}\n" + path.read_text(encoding="utf-8", errors="replace").rstrip("\n") + "\n"


def _is_worktree_of(folder: Path, root: Path) -> bool:
    """`folder` is a linked worktree of the hub's repo (never its running
    checkout or another clone) and is on BRANCH."""
    mine = _git(folder, "rev-parse", "--path-format=absolute", "--git-common-dir", check=False)
    hub = _git(root, "rev-parse", "--path-format=absolute", "--git-common-dir", check=False)
    own = _git(folder, "rev-parse", "--path-format=absolute", "--git-dir", check=False)
    top = _git(folder, "rev-parse", "--show-toplevel", check=False)
    hub_top = _git(root, "rev-parse", "--show-toplevel", check=False)
    return (bool(mine) and mine == hub and own != mine          # linked, not the main checkout
            and bool(top) and Path(top).resolve() == folder.resolve()
            and Path(top).resolve() != Path(hub_top).resolve()
            and _git(folder, "branch", "--show-current", check=False) == BRANCH)


def _git(folder: Path, *args: str, check: bool = True) -> str:
    try:
        result = subprocess.run(["git", *args], cwd=folder, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", creationflags=NO_WINDOW, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        if check:
            raise ProjectError(f"git {args[0]} could not run: {exc}") from None
        return ""
    if result.returncode != 0:
        if check:
            raise ProjectError(f"git {args[0]} failed: {result.stderr.strip()}")
        return ""
    return result.stdout.strip()
