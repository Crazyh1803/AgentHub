"""Folder health for the workbench cards (W4, Dan 2026-12-08).

For a project folder: whether it exists, when a file in it last changed,
which kinds of work it holds (Godot, OpenSCAD, prints, Flutter...), and its
git state (branch, uncommitted changes, commits not pushed). Nothing is
written anywhere; results are kept in memory for a few minutes, so the board
can ask often. Deleting this module removes the health line on the cards.
"""

import os
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from app.procs import NO_WINDOW

# Build output, caches and tool folders: never what Dan last worked on.
SKIP_DIRS = {".git", "node_modules", ".godot", "build", ".dart_tool", "__pycache__",
             ".venv", "venv", ".gradle", ".idea", ".vs", "dist", ".import", ".pytest_cache"}
# What a file says about the work: extension or file name -> label.
KINDS = {
    ".godot": "Godot", ".gd": "Godot", ".tscn": "Godot",
    ".scad": "OpenSCAD", ".fcstd": "FreeCAD", ".stl": "STL", ".3mf": "3MF", ".step": "STEP",
    ".blend": "Blender", ".ino": "Arduino", ".dart": "Flutter", "pubspec.yaml": "Flutter",
    ".py": "Python", "package.json": "Node", ".html": "Web", ".kt": "Android",
}
MAX_DEPTH = 4
MAX_ENTRIES = 20000          # a huge folder gives a partial answer, not a stuck page
GIT_TIMEOUT_S = 2.0
CACHE_S = 300

_cache: dict[str, tuple[float, dict]] = {}
_lock = threading.Lock()


def health(folder: Path, fresh: bool = False, now: float | None = None) -> dict:
    """The folder's health, from the cache when it is under CACHE_S old.

    {"exists", "changed_at" (ISO, UTC, or None), "kinds" (labels, sorted),
     "partial" (the walk stopped at MAX_ENTRIES), "git" (None when the folder
     is not a repo, else {"branch", "changes", "ahead", "error"})}"""
    key = str(folder)
    now = time.monotonic() if now is None else now
    with _lock:
        cached = _cache.get(key)
    if cached and not fresh and now - cached[0] < CACHE_S:
        return cached[1]
    result = scan(folder)
    with _lock:      # a scan started earlier never replaces one started later
        if key not in _cache or _cache[key][0] <= now:
            _cache[key] = (now, result)
    return result


def scan(folder: Path) -> dict:
    if not folder.is_dir():
        return {"exists": False, "changed_at": None, "kinds": [], "partial": False, "git": None}
    latest, kinds, partial = _walk(folder)
    changed = datetime.fromtimestamp(latest, timezone.utc).isoformat(timespec="seconds") if latest else None
    return {"exists": True, "changed_at": changed, "kinds": sorted(kinds), "partial": partial,
            "git": git_state(folder) if (folder / ".git").exists() else None}


def _walk(folder: Path) -> tuple[float, set[str], bool]:
    """Newest file time and the kinds found, down to MAX_DEPTH, skipping SKIP_DIRS."""
    latest, kinds, seen = 0.0, set(), 0
    stack = [(folder, 0)]
    while stack:
        current, depth = stack.pop()
        try:
            entries = os.scandir(current)
        except OSError:
            continue
        with entries:       # read one entry at a time: a huge folder stops at the limit
            for entry in entries:
                seen += 1
                if seen > MAX_ENTRIES:
                    return latest, kinds, True
                try:
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name not in SKIP_DIRS and depth + 1 < MAX_DEPTH:
                            stack.append((Path(entry.path), depth + 1))
                        continue
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    latest = max(latest, entry.stat(follow_symlinks=False).st_mtime)
                except OSError:
                    continue
                name = entry.name.lower()
                label = KINDS.get(name) or KINDS.get(os.path.splitext(name)[1])
                if label:
                    kinds.add(label)
    return latest, kinds, False


def git_state(folder: Path) -> dict:
    """Branch, uncommitted changes and unpushed commits from one
    `git status`, stopped after GIT_TIMEOUT_S so a locked repo never holds
    up the board."""
    state = {"branch": None, "changes": 0, "ahead": None, "error": None}
    git = shutil.which("git")
    if git is None:
        return state | {"error": "git not found"}
    try:
        result = subprocess.run(
            # A repo's own config must not run a program here (core.fsmonitor
            # names a hook that git status would start).
            [git, "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
             "status", "--porcelain=v2", "--branch", "--untracked-files=normal"],
            cwd=folder, capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=GIT_TIMEOUT_S, creationflags=NO_WINDOW,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"},
        )
    except subprocess.TimeoutExpired:
        return state | {"error": "git took too long"}
    except OSError as exc:
        return state | {"error": str(exc)}
    if result.returncode != 0:
        return state | {"error": (result.stderr.strip().splitlines() or ["git failed"])[-1]}
    for line in result.stdout.splitlines():
        if line.startswith("# branch.head "):
            head = line.removeprefix("# branch.head ")
            state["branch"] = None if head == "(detached)" else head
        elif line.startswith("# branch.ab "):
            ahead = line.split()[2]                    # "+3"
            state["ahead"] = int(ahead.lstrip("+"))
        elif line and not line.startswith("#"):
            state["changes"] += 1
    return state


def ago(stamp: str | None, now: datetime | None = None) -> str:
    """"just now", "5 min ago", "3 h ago", "12 d ago" for an ISO time."""
    if not stamp:
        return "never"
    try:
        then = datetime.fromisoformat(stamp)
    except ValueError:
        return "unknown"
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    seconds = ((now or datetime.now(timezone.utc)) - then).total_seconds()
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h ago"
    return f"{int(seconds // 86400)} d ago"


def forget(folder: Path | None = None) -> None:
    """Drop cached results (one folder, or all)."""
    with _lock:
        if folder is None:
            _cache.clear()
        else:
            _cache.pop(str(folder), None)
