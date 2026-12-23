"""Replies about how something looks (AC3, .ai/plans/answerable-checks.md).

Such a reply goes to the best quality position's model, never to the cheap
one that summed up the plan, and its brief asks for one before-and-after
picture. The run's page also shows each changed picture as it was, from the
hub's own commits (app/runs.py), so neither depends on the agent or on later
work. Which replies: Dan's tick in the reply bar; without one (the phone),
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
ASKED_FOR = re.compile(r"(?m)^4\. Save one picture as (assets/previews/reply_\d+_\d+_compare\.png): ")      # request()'s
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
    removed: list[str] = field(default_factory=list)
    lost: bool = False                              # pictures changed, but the run's commit isn't there


def shown(folder: Path, run, brief: str = "") -> Shown:
    """What the run's page shows for a reply about looks: only what the run
    changed, all of it from its own commits, so later work never alters it.
    `brief` says which file it was to save its comparison as."""
    changed = [rel for rel in _files(run) if Path(rel).suffix.lower() in TYPES]
    result = _result(folder, run["id"]) if changed else None
    if result is None:
        return Shown(lost=bool(changed))
    kept = _listed(folder, result, changed)
    pictures = [rel for rel in changed if rel in kept]
    asked = ASKED_FOR.search(brief.partition(HEADING)[2])
    comparison = asked[1] if asked and asked[1] in pictures else None
    others = [rel for rel in pictures if rel != comparison]
    base = _base(folder, run["id"])
    there = _listed(folder, base, changed) if base else set()
    removed = [rel for rel in changed if rel in there and rel not in kept]
    pairs, new = [p for p in others if p in there], [p for p in others if p not in there]
    new_shown = [] if comparison or pairs else new[:MAX_PAIRS]
    return Shown(comparison, pairs[:MAX_PAIRS], new_shown,
                 len(others) - len(pairs[:MAX_PAIRS]) - len(new_shown) + len(removed[MAX_PAIRS:]),
                 removed=removed[:MAX_PAIRS])


def saved(folder: Path, run_id: int, files: list[str]) -> set[str]:
    """Which of these pictures the run's own commit has."""
    pictures = [rel for rel in files if Path(rel).suffix.lower() in TYPES]
    result = _result(folder, run_id) if pictures else None
    return _listed(folder, result, pictures) if result else set()


def main_pictures(folder: Path, run_id: int, files: list[str]) -> list[str]:
    """Of the files a check was about, its main pictures (as outputs.for_check()
    picks them), read from the run's own commit."""
    kept = saved(folder, run_id, files)
    pictures = [rel for rel in files if rel in kept]
    for pattern in outputs.OVERVIEWS:
        found = [rel for rel in pictures if pattern.search(Path(rel).stem.lower())]
        if found:
            return found[:MAX_PAIRS]
    return pictures[:MAX_PAIRS]


def picture(folder: Path, run_id: int, rel: str, after: bool) -> bytes | None:
    """A picture as it was just before the run, or as the run left it (`after`), or None."""
    if ("\0" in rel or Path(rel).suffix.lower() not in TYPES
            or rel.replace("\\", "/").split("/")[0].casefold() == "runs"):
        return None
    commit = _result(folder, run_id) if after else _base(folder, run_id)
    if commit is None or rel not in _listed(folder, commit, [rel]):
        return None
    size = _git(folder, "cat-file", "-s", f"{commit}:{rel}")
    if size is None or int(size) > MAX_BYTES:
        return None
    return _git(folder, "cat-file", "blob", f"{commit}:{rel}")


def _listed(folder: Path, commit: str, paths: list[str]) -> set[str]:
    """Which of these files the project had in that commit."""
    found: set[str] = set()
    for start in range(0, len(paths), 100):         # Windows refuses a very long command
        listed = _git(folder, "--literal-pathspecs", "ls-tree", "-r", "--name-only", "-z", commit, "--",
                      *paths[start:start + 100]) or b""
        found |= set(listed.decode("utf-8", "replace").split("\0"))
    return found & set(paths)


def _files(run) -> list[str]:
    return json.loads(run["files_changed"] or "[]")


def _base(folder: Path, run_id: int) -> str | None:
    """The commit the run started from: its snapshot, else the one before its own."""
    result = _result(folder, run_id)
    return _find(folder, f"hub: snapshot before run {run_id}", whole=True) or (result and f"{result}~1")


def _result(folder: Path, run_id: int) -> str | None:
    """The run's own commit: the project as it left it."""
    return _find(folder, f"hub: run {run_id} - ")


def _find(folder: Path, subject: str, whole: bool = False) -> str | None:
    found = _git(folder, "log", "--all", "--format=%H %s", "--fixed-strings", "--grep", subject) or b""
    for line in found.decode("utf-8", "replace").splitlines():
        sha, _, text = line.partition(" ")
        if text == subject if whole else text.startswith(subject):
            return sha
    return None


def _git(folder: Path, *args: str) -> bytes | None:
    """git's output as bytes (a picture isn't text), or None if it failed."""
    git = shutil.which("git")
    if git is None:
        return None
    try:
        done = subprocess.run([git, *args], cwd=folder, capture_output=True, timeout=GIT_TIMEOUT_S, creationflags=NO_WINDOW)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        log.warning(f"the picture before a run couldn't be read: {exc}")
        return None
    return done.stdout if done.returncode == 0 else None
