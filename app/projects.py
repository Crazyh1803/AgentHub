"""Project types and project creation."""

import os
import re
import shutil
import stat
import sqlite3
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path

import yaml

from app import state
from app.procs import NO_WINDOW

# Every project gets these, whatever its type defines.
ALWAYS_FOLDERS = ("notes", "assets", "runs")

# Letters, digits, spaces, dashes and underscores: safe as a Windows folder name.
NAME_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,62}")


class ProjectError(Exception):
    """A project could not be created; the message is shown to the user."""


def load_types(types_dir: Path) -> dict[str, dict]:
    """Read every types/*.yaml, keyed by the type's name."""
    types = {}
    for path in sorted(types_dir.glob("*.yaml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        types[data["name"]] = data
    return types


def list_projects(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM projects ORDER BY id DESC").fetchall()


def sidebar_projects(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Projects for the sidebar: pinned first, then the most recently active.

    Each row has `id`, `uid`, `name`, `type`, `status` (its board bucket),
    `pinned` and `state`: the status of the project's latest task (pending,
    running, done, failed), or None."""
    return conn.execute(
        """
        SELECT p.id, p.uid, p.name, p.type, p.status, p.pinned,
               (SELECT t.status FROM tasks t WHERE t.project_id = p.id
                ORDER BY t.id DESC LIMIT 1) AS state,
               COALESCE((SELECT MAX(t.created_at) FROM tasks t WHERE t.project_id = p.id),
                        p.created_at) AS active_at
        FROM projects p
        ORDER BY p.pinned DESC, active_at DESC, p.id DESC
        """
    ).fetchall()


OTHER_GROUP = "Other"


def sidebar_groups(rows, types: dict[str, dict]) -> list[dict]:
    """The sidebar's projects grouped by their type's `group` (Games, Apps,
    ...), in `group_order`. Types without a group, and projects of a type
    that no longer exists, go under "Other" at the end. Each group is
    {"key", "label", "items"}; items keep the order of `rows`."""
    groups: dict[str, dict] = {}
    for row in rows:
        project_type = types.get(row["type"], {})
        label = str(project_type.get("group") or OTHER_GROUP)
        order = project_type.get("group_order")
        order = order if isinstance(order, int) and label != OTHER_GROUP else 999
        group = groups.setdefault(label, {"key": _group_key(label), "label": label,
                                          "order": order, "items": []})
        group["order"] = min(group["order"], order)
        group["items"].append(row)
    return sorted(groups.values(), key=lambda g: (g["order"], g["label"]))


def _group_key(label: str) -> str:
    """A cookie- and id-safe name for a group: "Print & model" -> "print-model"."""
    return "-".join("".join(c if c.isalnum() else " " for c in label.lower()).split()) or "other"


def set_pinned(conn: sqlite3.Connection, project_id: int, pinned: bool, uid: str | None = None) -> None:
    """With `uid`, only if the row still has it (its id may have been reused)."""
    if uid is None:
        conn.execute("UPDATE projects SET pinned = ? WHERE id = ?", (int(pinned), project_id))
    else:
        conn.execute("UPDATE projects SET pinned = ? WHERE id = ? AND uid = ?", (int(pinned), project_id, uid))
    conn.commit()


def get_project(conn: sqlite3.Connection, project_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()


def get_project_by_uid(conn: sqlite3.Connection, uid: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM projects WHERE uid = ?", (uid,)).fetchone()


def create_project(
    conn: sqlite3.Connection,
    projects_root: Path,
    project_type: dict,
    name: str,
    goal: str = "",
    files: dict[str, str] | None = None,
) -> Path:
    """Create the folder, files, git repo and DB row. Returns the folder.

    `files` (relative path -> text) are written before the first commit,
    e.g. notes/idea.md for a project made from an idea."""
    name = name.strip()
    if not NAME_PATTERN.fullmatch(name):
        raise ProjectError(
            "Name must start with a letter or digit and use only letters, "
            "digits, spaces, dashes and underscores (63 characters at most)."
        )
    folder = projects_root / name
    if folder.exists():
        raise ProjectError(f"A folder named '{name}' already exists in {projects_root}.")
    git = shutil.which("git")
    if git is None:
        raise ProjectError("git was not found on PATH; it is needed to create a project.")
    if not _git_knows_user(git, projects_root):
        raise ProjectError(
            "Git does not know who you are yet, so it cannot commit. Run these "
            "once in a terminal, then try again: "
            'git config --global user.name "Your Name" and '
            'git config --global user.email "you@example.com"'
        )

    created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    folder.mkdir(parents=True)
    try:
        for sub in dict.fromkeys([*project_type.get("folders", []), *ALWAYS_FOLDERS]):
            (folder / sub).mkdir(parents=True, exist_ok=True)
        _keep_empty_folders(folder)
        _write_project_yaml(folder, name, project_type, goal.strip(), created_at)
        (folder / "decisions.md").write_text("", encoding="utf-8")
        state.ensure(folder)
        for rel, text in (files or {}).items():
            path = folder / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

        _git(git, folder, "init")
        _git(git, folder, "add", "-A")
        _git(git, folder, "commit", "-m", f"hub: create project {name}")

        conn.execute(
            "INSERT INTO projects (name, type, status, path, created_at, uid) VALUES (?, ?, ?, ?, ?, ?)",
            (name, project_type["name"], "parked", str(folder), created_at, uuid.uuid4().hex),
        )
        conn.commit()
    except Exception:
        # Leave nothing half-made behind, so the same name can be tried again.
        _remove_folder(folder)
        raise
    return folder


def _not_ignored(git: str, folder: Path, paths: list[str]) -> list[str]:
    """The paths the repo doesn't ignore (`git add` refuses ignored ones),
    less any this checkout never commits (runs.NEVER_COMMIT_KEY: Hub
    Maintenance's records, whatever a .gitignore on its branch says)."""
    result = subprocess.run([git, "check-ignore", "--", *paths], cwd=folder, capture_output=True,
                            text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    ignored = set(result.stdout.splitlines()) if result.returncode == 0 else set()
    never = subprocess.run([git, "config", "--get", "agenthub.neverCommit"], cwd=folder, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    reserved = never.stdout.split() if never.returncode == 0 else []
    return [path for path in paths if path not in ignored
            and not any(path == r or path.startswith(r + "/") for r in reserved)]


def is_standing(project_type: dict | None) -> bool:
    """A standing type (Ideas, Sketchbook) has one project the hub keeps."""
    return bool((project_type or {}).get("standing"))


def addable_types(types: dict[str, dict]) -> list[dict]:
    """The types the add-project forms offer: every type but the standing ones."""
    return [t for t in types.values() if not is_standing(t)]


def ensure_standing(conn: sqlite3.Connection, projects_root: Path, types: dict[str, dict],
                    prepare=None) -> list[str]:
    """Create the project of each standing type that has none, named after
    the type's label and pinned. A folder of that name that isn't a project
    yet is added as one. `prepare(type, folder)` runs first and may make the
    folder (Hub Maintenance's worktree) or raise ProjectError; a type with
    `worktree:` is skipped without one, never made as a plain folder. Returns the
    problems, one line each; never raises, so the hub still starts without
    git configured."""
    problems = []
    for project_type in types.values():
        if not is_standing(project_type):
            continue
        if conn.execute("SELECT 1 FROM projects WHERE type = ?", (project_type["name"],)).fetchone():
            continue
        if project_type.get("worktree") and prepare is None:
            continue
        name = str(project_type.get("label") or project_type["name"])
        try:
            if prepare is not None:
                prepare(project_type, projects_root / name)
            if (projects_root / name).exists():
                import_project(conn, project_type, str(projects_root / name), name)
            else:
                create_project(conn, projects_root, project_type, name)
            row = conn.execute("SELECT id FROM projects WHERE name = ?", (name,)).fetchone()
            set_pinned(conn, row["id"], True)
        except ProjectError as exc:
            problems.append(f"{name}: {exc}")
    return problems


def import_project(
    conn: sqlite3.Connection,
    project_type: dict,
    folder_text: str,
    name: str = "",
    goal: str = "",
    adopt_id: int | None = None,
) -> Path:
    """Add a folder that already exists as a project. Returns the folder.

    Only what is missing is added: project.yaml, decisions.md, notes/,
    assets/, runs/, and a git repo if there is none. Nothing that exists is
    changed, and the commit holds only the files the hub added.

    `adopt_id` (W5, app/watch.py): the folder is that watch-only project.
    Its row is updated in place (same id, uid and card) instead of a new one,
    and a new repo commits only the hub's files, never what was there.
    """
    folder = Path(folder_text.strip().strip('"').strip()).expanduser()
    if not folder_text.strip() or not folder.is_absolute():
        raise ProjectError("Give the folder's full path, like C:\\Users\\you\\Coding\\MyApp.")
    if not folder.is_dir():
        raise ProjectError(f"There is no folder at {folder}.")
    folder = folder.resolve()
    name = (name.strip() or folder.name).strip()
    if not 0 < len(name) <= 63 or not name.isprintable():
        raise ProjectError("Give the project a name of 63 characters at most.")
    projects = [row for row in list_projects(conn) if row["id"] != adopt_id]
    for row in projects:
        if Path(row["path"]).resolve() == folder:
            raise ProjectError(f"That folder is already the project '{row['name']}'.")
    for row in projects:
        if row["name"].lower() == name.lower():
            raise ProjectError(f"There is already a project named '{name}'. Pick another name.")
    git = shutil.which("git")
    if git is None:
        raise ProjectError("git was not found on PATH; it is needed to add a project.")
    top = subprocess.run(
        [git, "rev-parse", "--show-toplevel"], cwd=folder, capture_output=True, text=True, shell=False,
        creationflags=NO_WINDOW,
    )
    has_repo = top.returncode == 0
    if not has_repo and (folder / ".git").exists():
        raise ProjectError(
            f"{folder} has a .git that git can't read (a damaged repo?). Fix or move it first; "
            "the hub won't start a new repo over it."
        )
    if has_repo and Path(top.stdout.strip()).resolve() != folder:
        raise ProjectError(
            f"That folder is inside the git repo at {Path(top.stdout.strip())}. "
            "Add that folder instead, so the hub's commits cover the whole repo."
        )
    if not _git_knows_user(git, folder):
        raise ProjectError(
            "Git does not know who you are yet, so it cannot commit. Run these "
            "once in a terminal, then try again: "
            'git config --global user.name "Your Name" and '
            'git config --global user.email "you@example.com"'
        )

    created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    added: list[Path] = []          # everything the hub creates, to undo on failure
    try:
        for sub in ALWAYS_FOLDERS:
            if not (folder / sub).exists():
                (folder / sub).mkdir()
                (folder / sub / ".gitkeep").write_text("", encoding="utf-8")
                added.append(folder / sub)
        if not (folder / "project.yaml").exists():
            _write_project_yaml(folder, name, project_type, goal.strip(), created_at)
            added.append(folder / "project.yaml")
        if not (folder / "decisions.md").exists():
            (folder / "decisions.md").write_text("", encoding="utf-8")
            added.append(folder / "decisions.md")
        if not (folder / state.FILE).exists():
            added.append(state.ensure(folder))

        if not has_repo and adopt_id is not None:
            paths = [path.relative_to(folder).as_posix() for path in added]
            _git(git, folder, "init")
            added.append(folder / ".git")
            _git(git, folder, "add", "--", *paths)
            _git(git, folder, "commit", "-m", f"hub: add project files for {name}", "--", *paths)
        elif not has_repo:
            _git(git, folder, "init")
            added.append(folder / ".git")
            _git(git, folder, "add", "-A")
            _git(git, folder, "commit", "-m", f"hub: add project {name}")
        elif added:
            # Files the repo ignores stay out (Hub Maintenance keeps its
            # records out of the hub's history: app/hub_project.py).
            paths = _not_ignored(git, folder, [path.relative_to(folder).as_posix() for path in added])
            if paths:
                _git(git, folder, "add", "--", *paths)
                # Commit only these paths, never work the user had staged.
                _git(git, folder, "commit", "-m", f"hub: add project files for {name}", "--", *paths)

        if adopt_id is not None:
            changed = conn.execute(
                "UPDATE projects SET name = ?, type = ?, watch_only = 0 WHERE id = ? AND watch_only = 1",
                (name, project_type["name"], adopt_id)).rowcount
            if changed != 1:
                raise ProjectError("That folder is no longer a watched project.")
        else:
            conn.execute(
                "INSERT INTO projects (name, type, status, path, created_at, uid) VALUES (?, ?, ?, ?, ?, ?)",
                (name, project_type["name"], "parked", str(folder), created_at, uuid.uuid4().hex),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        if has_repo and added:      # unstage what was added, best effort
            subprocess.run(
                [git, "reset", "-q", "--", *[p.relative_to(folder).as_posix() for p in added]],
                cwd=folder, capture_output=True, shell=False, creationflags=NO_WINDOW
            )
        for path in reversed(added):
            if path.is_dir():
                _remove_folder(path)
            else:
                path.unlink(missing_ok=True)
        raise
    return folder


def delete_project(
    conn: sqlite3.Connection, project_id: int, projects_root: Path, remove_folder: bool = False
) -> None:
    """Remove a project from the hub: its row, tasks, runs and asset index.

    The folder stays on disk unless remove_folder is set, and even then only a
    folder inside projects_root is deleted, never one somewhere else.
    """
    project = get_project(conn, project_id)
    if project is None:
        raise ProjectError("That project does not exist.")
    folder = Path(project["path"])
    if remove_folder and project["watch_only"]:
        raise ProjectError("This folder is only watched: the hub never deletes it.")
    if remove_folder and folder.exists():
        if not folder.resolve().is_relative_to(projects_root.resolve()):
            raise ProjectError(
                f"The folder {folder} is outside {projects_root}, so the hub will not delete it."
            )
        try:
            _remove_folder(folder)
        except OSError as exc:
            raise ProjectError(f"Could not delete {folder}: {exc}. Close any program using it.")
    conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))  # cascades
    conn.commit()


def _git_knows_user(git: str, cwd: Path) -> bool:
    """True if git has a name and email to commit with."""
    for ident in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        result = subprocess.run([git, "var", ident], cwd=cwd, capture_output=True, shell=False,
                                creationflags=NO_WINDOW)
        if result.returncode != 0:
            return False
    return True


def _remove_folder(folder: Path) -> None:
    """Delete a folder this module just created. Git marks its object files
    read-only, which Windows refuses to delete until the flag is cleared."""
    def clear_read_only(function, path, _exc):
        os.chmod(path, stat.S_IWRITE)
        function(path)

    shutil.rmtree(folder, onexc=clear_read_only)


def _write_project_yaml(folder: Path, name: str, project_type: dict, goal: str, created_at: str) -> None:
    """`conventions` starts as the type's own (every brief carries it)."""
    data = {
        "name": name,
        "type": project_type["name"],
        "status": "active",
        "created": created_at,
        "goal": goal,
        "stack": "",
        "conventions": str(project_type.get("conventions") or "").strip(),
    }
    text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    (folder / "project.yaml").write_text(text, encoding="utf-8")


def _keep_empty_folders(folder: Path) -> None:
    """Git does not track empty folders, so give each one a .gitkeep."""
    for path in folder.rglob("*"):
        if path.is_dir() and not any(path.iterdir()):
            (path / ".gitkeep").write_text("", encoding="utf-8")


def _git(git: str, folder: Path, *args: str) -> None:
    result = subprocess.run(
        [git, *args], cwd=folder, capture_output=True, text=True, shell=False, creationflags=NO_WINDOW
    )
    if result.returncode != 0:
        raise ProjectError(
            f"git {args[0]} failed in {folder}: {result.stderr.strip()}"
        )
