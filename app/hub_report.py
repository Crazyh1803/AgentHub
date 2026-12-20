"""Report to Hub Maintenance (M5, .ai/plans/self-maintenance.md).

A run that failed because of the hub, not the project (exit 125 "Hub
error", or a Python traceback through the hub's own app/ code), isn't the
project's agent's to fix. Its page offers Report to Hub Maintenance: the
Hub Maintenance page opens with a task already written (what failed, where,
the end of the log with anything that looks secret hidden). Dan reads it
and sends it; nothing is sent by itself.

Deleting this file, its link and the project page's `report` parameter
leaves runs as they were.
"""

import os
import re
from pathlib import Path

from app import fixretry, reports
from app.settings import ROOT
from app.stopping import EXIT_STOPPED

HUB_ERROR = fixretry.HUB_ERROR
LOG_LINES = 80
TITLE_PREFIX = "Hub error: "
_TRACEBACK = "Traceback (most recent call last)"
# A traceback's heading on a line of its own (or after the hub's "Hub error: "),
# and its frame lines exactly as Python prints them.
_HEADING = re.compile(r"(?:Hub error[^:]*: )?Traceback \(most recent call last\):")
_FRAME = re.compile(r'  File "([^"]+)", line \d+(?:, in .+)?')


def is_hub_side(run, hub_root: Path = ROOT) -> bool:
    """A finished, failed run whose failure is the hub's own."""
    if run["finished_at"] is None or run["exit_code"] in (0, None, EXIT_STOPPED):
        return False
    if run["exit_code"] == HUB_ERROR:
        return True
    return any(_hub_frame(text, hub_root) for text in (run["stdout"], run["stderr"]))


def title(run) -> str:
    return f"{TITLE_PREFIX}run #{run['id']} in {run['project_name']} failed in the hub"


def description(run) -> str:
    """The task for Hub Maintenance's agent, secrets hidden."""
    command = reports.redact((run["command"] or "").strip())
    who = f"the hub tool `{run['agent']}`" if command else f"the agent `{run['agent']}`"
    parts = [
        f"Run #{run['id']} in the project \"{run['project_name']}\" failed, and the failure is the "
        f"hub's, not the project's (exit code {run['exit_code']}). It was {who}, for the task "
        f"\"{run['title']}\".",
    ]
    if command:
        parts.append(f"Command the hub ran:\n```\n{command}\n```")
    # Each whole stream is redacted before its tail is cut, so a secret that
    # starts above the cut (a PEM block) is still recognised.
    parts.append(fixretry.log_tail(reports.redact(run["stdout"] or ""), reports.redact(run["stderr"] or ""),
                                   LOG_LINES))
    parts.append("Find the cause in the hub's code, fix it with the smallest change, and add a test "
                 "that fails without the fix. Follow CLAUDE.md and ARCHITECTURE.md.")
    return reports.redact("\n\n".join(parts))


def _hub_frame(text: str | None, hub_root: Path) -> bool:
    """A Python traceback with a frame in the hub's own app/ folder: only
    the `File "...", line N` lines between a traceback's heading and its
    exception line count, so a path quoted elsewhere in the log doesn't."""
    if not text or _TRACEBACK not in text:
        return False
    app = _folded(str(hub_root / "app"))
    inside = False
    for line in text.splitlines():
        if _HEADING.fullmatch(line.rstrip()):
            inside = True
            continue
        if not inside:
            continue
        if not line.startswith((" ", "\t")):
            inside = False          # the exception line ends this traceback
            continue
        frame = _FRAME.fullmatch(line.rstrip())
        if frame and _folded(frame.group(1)).startswith(app + "/"):
            return True
    return False


def _folded(path: str) -> str:
    """Compared the way Windows compares paths: normalized (no `..`), either
    slash, any case."""
    return os.path.normpath(path.replace("\\", "/")).replace("\\", "/").rstrip("/").casefold()
