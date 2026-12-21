"""STATE.md: where a project stands, in every brief (v0.4, Dan 2026-11-30).

A short file at the project root. Agents keep the sections above
`## Recent runs` (an output rule asks them to); the hub rewrites
`## Recent runs` after every run, with no tokens, so the file is never
wholly stale. New and imported projects get it at once; older projects
get it on their next run (`ensure()`).

The packer reads it (app/packer.py); nothing else depends on it.
"""

import json
import logging
from collections.abc import Mapping, Sequence
from pathlib import Path

from app.stopping import EXIT_STOPPED

FILE = "STATE.md"
RECENT = "## Recent runs"
RECENT_RUNS = 8         # how many runs the hub lists
FILES_PER_RUN = 3       # files named per run; the rest are counted

TEMPLATE = f"""# State
<!-- Where this project stands. Agents keep the sections above Recent runs short:
     replace stale lines, don't append. The hub writes Recent runs itself. -->

## Where things stand

## Works

## Broken or unfinished

## Next

## Watch out for

{RECENT}
"""


SHOWN = {"now": "## Where things stand", "broken": "## Broken or unfinished", "next": "## Next"}


def summary(folder: Path, lines: int = 2) -> dict[str, list[str]]:
    """RV23: the first lines of the sections the project page shows on top
    (SHOWN), without list marks or comments; empty lists when there is no file."""
    path = Path(folder) / FILE
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        text = ""
    except OSError as error:        # unreadable is not missing: say so in the log
        logging.getLogger("agenthub").warning("could not read %s: %s", path, error)
        text = ""
    found = {key: [] for key in SHOWN}
    heading = None
    in_comment = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("<!--"):
            in_comment = "-->" not in line
            continue
        if in_comment:
            in_comment = "-->" not in line
            continue
        if line.startswith("## "):
            heading = next((key for key, title in SHOWN.items() if line == title), None)
        elif heading and line and len(found[heading]) < lines:
            found[heading].append(line.lstrip("-* ").strip())
    return found


def ensure(folder: Path) -> Path:
    """The project's STATE.md, created from the template if it is missing."""
    path = folder / FILE
    if not path.exists():
        path.write_text(TEMPLATE, encoding="utf-8")
    return path


def write_recent(folder: Path, runs: Sequence[Mapping]) -> None:
    """Replace the `## Recent runs` section (to the end of the file) with
    `runs`, newest first. Each run has id, title, agent, exit_code and
    files_changed (a list, or JSON text as stored)."""
    path = ensure(folder)
    text = path.read_text(encoding="utf-8")
    head = text.split(RECENT, 1)[0].rstrip("\n")
    lines = [run_line(run) for run in runs[:RECENT_RUNS]] or ["None yet."]
    path.write_text(f"{head}\n\n{RECENT}\n" + "\n".join(lines) + "\n", encoding="utf-8")


def run_line(run: Mapping) -> str:
    """"- #110 Plan 94, step 12: Detail pass: gemini, done; world/a.tscn, src/b.gd +4 more"."""
    files = run["files_changed"]
    if isinstance(files, str):
        files = json.loads(files or "[]")
    files = [f for f in files or [] if not f.startswith("runs/") and f != FILE]
    status = "done" if run["exit_code"] == 0 else "stopped" if run["exit_code"] == EXIT_STOPPED else "failed"
    line = f"- #{run['id']} {run['title']}: {run['agent']}, {status}"
    if files:
        named = ", ".join(files[:FILES_PER_RUN])
        more = len(files) - FILES_PER_RUN
        line += f"; {named}" + (f" +{more} more" if more > 0 else "")
    return line
