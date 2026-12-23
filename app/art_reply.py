"""Replies about how something looks (AC3, .ai/plans/answerable-checks.md).

Such a reply goes to the best quality position's model, never to the cheap
one that summed up the plan, and its brief asks for one before-and-after
picture. The run's page also shows each changed picture as it was, from the
hub's own snapshot commit (app/runs.py), so the before never depends on the
agent. Which replies: Dan's tick in the reply bar; without one (the phone),
`is_art_thread()`.
"""
import json
import re
import shutil
import sqlite3
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from app import outputs
from app.log import log
from app.procs import NO_WINDOW

HEADING = "## Dan judges this by eye: show him a before and after"
THREAD_RUNS = 8             # how far back a conversation is about art
MAX_PAIRS = 3
MAX_BYTES = 25 * 1024 * 1024
GIT_TIMEOUT_S = 20
TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}
ART = set(TYPES) | outputs.MODELS | outputs.VIDEOS
# A plan's planner or summary run, and follow-ups of one: written by the cheap planning model.
CHEAP = re.compile(r"^(?:Follow-up: )?Plan(?:: | \d+: summary$)")


def is_art_thread(conn: sqlite3.Connection, run_id: int) -> bool:
    """Whether this run or one shortly before it in the conversation made or changed art."""
    seen, next_id = set(), run_id
    while next_id is not None and next_id not in seen and len(seen) < THREAD_RUNS:
        seen.add(next_id)
        run = conn.execute("SELECT runs.files_changed, tasks.follows_run_id FROM runs JOIN tasks ON tasks.id = runs.task_id "
                           "WHERE runs.id = ?", (next_id,)).fetchone()     # not its texts: pages ask this
        if run is None:
            return False
        if any(Path(rel).suffix.lower() in ART for rel in _files(run)):
            return True
        next_id = run["follows_run_id"]
    return False


def request(follows: int) -> str:
    """What the brief of a reply about looks adds."""
    path = f"assets/previews/reply_{follows}_{datetime.now():%H%M%S}_compare.png"
    return (f"\n\n{HEADING}\n"
            "He doesn't read code. If he only asks a question, answer it and skip this section. Otherwise:\n"
            "1. Before you change anything, open the pictures concerned and keep a copy of how it looks now.\n"
            "2. Change only what he asks for. Everything else stays as it was. Work from the existing picture "
            "or the approved look; don't redraw it from memory.\n"
            "3. Open your result and compare it with the before yourself. If the change he asked for isn't plain "
            "to see, or something else got worse, fix that first.\n"
            f"4. Save one picture as {path}: Before on the left, After on the right, the same size and pose, large "
            "enough to judge, as it looks in use (in the game, in real colours; no masks or single layers), each "
            "with its label, and the approved look beside them if there is one.\n"
            f"5. End your report with the line CHECK PICTURE: {path}\n"
            "In your summary, say in plain words what he should see changed. If you couldn't make the change, "
            "say so and save no picture: never a placeholder.")


@dataclass
class Shown:
    comparison: str | None = None                   # the agent's own before-and-after picture
    pairs: list[str] = field(default_factory=list)  # changed pictures that were there before
    new: list[str] = field(default_factory=list)    # pictures there was no before of
    more: int = 0


def shown(folder: Path, run) -> Shown:
    """What the run's page shows for a reply about looks."""
    main, rest = outputs.for_check(folder, outputs.check_files(folder, _files(run), run["stdout"], tool=False))
    pictures = [o.path for o in main + rest.files if o.kind == "image" and Path(o.path).suffix.lower() in TYPES]
    found = Shown(next((p for p in pictures if outputs.OVERVIEWS[0].search(Path(p).stem.lower())), None))
    others = [p for p in pictures if p != found.comparison]
    there = existed(folder, run["id"], others)
    pairs, new = [p for p in others if p in there], [p for p in others if p not in there]
    found.pairs, found.new = pairs[:MAX_PAIRS], new[:MAX_PAIRS]
    found.more = len(others) - len(found.pairs) - len(found.new)
    return found


def existed(folder: Path, run_id: int, paths: list[str]) -> set[str]:
    """Which of these files the project had just before the run."""
    base = _base(folder, run_id) if paths else None
    return _listed(folder, base, paths) if base is not None else set()


def _listed(folder: Path, base: str, paths: list[str]) -> set[str]:
    listed = _git(folder, "--literal-pathspecs", "ls-tree", "-r", "--name-only", "-z", base, "--", *paths) or b""
    return set(listed.decode("utf-8", "replace").split("\0")) & set(paths)


def before(folder: Path, run_id: int, rel: str) -> bytes | None:
    """A picture as it was just before the run, or None."""
    parts = rel.replace("\\", "/").split("/")
    if Path(rel).suffix.lower() not in TYPES or parts[0].casefold() == "runs":
        return None
    base = _base(folder, run_id)
    if base is None or rel not in _listed(folder, base, [rel]):
        return None
    size = _git(folder, "cat-file", "-s", f"{base}:{rel}")
    if size is None or int(size) > MAX_BYTES:
        return None
    return _git(folder, "cat-file", "blob", f"{base}:{rel}")


def _files(run) -> list[str]:
    return json.loads(run["files_changed"] or "[]")


def _base(folder: Path, run_id: int) -> str | None:
    """The commit the run started from: its snapshot, else the one before its own commit."""
    for subject, whole, commit in ((f"hub: snapshot before run {run_id}", True, "{}"), (f"hub: run {run_id} - ", False, "{}~1")):
        found = _git(folder, "log", "--all", "--format=%H %s", "--fixed-strings", "--grep", subject) or b""
        for line in found.decode("utf-8", "replace").splitlines():
            sha, _, text = line.partition(" ")
            if text == subject if whole else text.startswith(subject):
                return commit.format(sha)
    return None


def _git(folder: Path, *args: str) -> bytes | None:
    """git's output as bytes (a picture isn't text), or None if it failed."""
    git = shutil.which("git")
    if git is None:
        return None
    try:
        done = subprocess.run([git, *args], cwd=folder, capture_output=True, timeout=GIT_TIMEOUT_S, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning(f"the picture before a run couldn't be read: {exc}")
        return None
    return done.stdout if done.returncode == 0 else None
