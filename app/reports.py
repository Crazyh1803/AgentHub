"""How a finished task or plan reports back, and whether it may ask first
(R1, Dan 2026-12-09, `.ai/plans/conversational-reports.md`).

`config/reports.yaml` holds two values, read at each use:
- `style`: `detailed` (the run page as it was) or `summary` (a short note:
  done, needs you, next; the details folded underneath).
- `ask_first`: `off` or `when_unclear` (an agent may come back with at most
  three questions before it starts a task or writes a plan).

Settings > General changes them. With `summary`, a single task's brief asks
for a SUMMARY block (R2) and the run page shows it on top. Deleting this
module means removing its calls in main.py.
"""

import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path

import yaml

from app.settings import ROOT

CONFIG_FILE = ROOT / "config" / "reports.yaml"
STYLES = ("detailed", "summary")
ASK_FIRST = ("off", "when_unclear")
_lock = threading.Lock()     # two saves at once never lose one's change


@dataclass(frozen=True)
class Reports:
    style: str = "detailed"
    ask_first: str = "off"


def load(path: Path = CONFIG_FILE) -> Reports:
    """The saved choice; the default for anything missing or unknown."""
    try:
        return _parse(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return Reports()


def _parse(text: str) -> Reports:
    try:
        raw = yaml.safe_load(text) or {}
    except yaml.YAMLError:
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    style = raw.get("style") if raw.get("style") in STYLES else Reports.style
    ask = raw.get("ask_first")
    ask = "off" if ask is False else ask        # YAML reads a bare `off` as false
    ask = ask if ask in ASK_FIRST else Reports.ask_first
    return Reports(style=style, ask_first=ask)


def save(key: str, value: str, path: Path = CONFIG_FILE) -> None:
    """Set `style` or `ask_first`, keeping the file's other lines and comments.
    Raises ValueError for an unknown key or value. A reader never sees half a
    file (written beside it, then swapped in)."""
    allowed = {"style": STYLES, "ask_first": ASK_FIRST}.get(key)
    if allowed is None or value not in allowed:
        raise ValueError(f"Unknown setting {key}: {value}")
    with _lock:
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
        # The whole value, up to a comment or the line's end.
        line = re.compile(rf"(?m)^{key}:[ \t]*[^\n#]*?(?=[ \t]*(?:#|$))")
        text, count = line.subn(f"{key}: {value}", text, count=1)
        if count == 0:
            text = text.rstrip("\n") + ("\n" if text else "") + f"{key}: {value}\n"
        try:
            saved = yaml.safe_load(text)
        except yaml.YAMLError:
            saved = None
        stored = saved.get(key) if isinstance(saved, dict) else None
        if ("off" if stored is False else stored) != value:
            raise ValueError(f"{path.name} can't be read; fix it by hand, then try again.")
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(text, encoding="utf-8", newline="")     # keep LF on Windows
        os.replace(temporary, path)


# --- the summary a run ends with (R2) -------------------------------------------

LABELS = {"done": "Done", "needs you": "Needs you", "next": "Next"}

SUMMARY_RULE = """\
- Then end your reply with this block, in plain words for the person who sent the
  task (no code, a line or two each; write "nothing" when there is none):
  SUMMARY
  Done: what you did and what it changed.
  Needs you: anything they must do, decide or check.
  Next: what you recommend doing next.
  END SUMMARY"""

_START = re.compile(r"^\W*summary\W*$", re.IGNORECASE)
_END = re.compile(r"^\W*end summary\W*$", re.IGNORECASE)
_LABEL = re.compile(r"^[\s\-*>#]*(done|needs you|next)\W*?:\**\s*(.*)$", re.IGNORECASE)


def with_summary(output_rules: str) -> str:
    """The brief's output rules with the summary block asked for."""
    return f"{output_rules.rstrip()}\n{SUMMARY_RULE}"


def parse_summary(text: str | None) -> dict[str, str] | None:
    """The last complete SUMMARY ... END SUMMARY block in a run's output:
    {"Done", "Needs you", "Next"} (a part the agent left out is ""), or None
    if there is none. A block cut off before END SUMMARY doesn't count.
    Tolerates markdown around the labels (bullets, bold, a heading)."""
    lines = (text or "").splitlines()
    starts = [i for i, line in enumerate(lines) if _START.match(line.strip())]
    for start in reversed(starts):
        parts: dict[str, list[str]] = {}
        current = None
        closed = False
        for line in lines[start + 1:]:
            stripped = line.strip()
            if _END.match(stripped):
                closed = True
                break
            if _START.match(stripped):      # another block began: this one was never closed
                break
            if stripped.startswith("```"):
                continue
            label = _LABEL.match(stripped)
            if label:
                current = LABELS[label.group(1).lower()]
                parts[current] = [label.group(2).strip().strip("*").strip()]
            elif current and stripped:
                parts[current].append(stripped)
        found = {name: " ".join(w for w in parts.get(name, []) if w) for name in LABELS.values()}
        if closed and any(found.values()):
            return found
    return None
