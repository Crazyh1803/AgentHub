"""How a finished task or plan reports back, and whether it may ask first
(R1, Dan 2026-12-09, `.ai/plans/conversational-reports.md`).

`config/reports.yaml` holds two values, read at each use:
- `style`: `detailed` (the run page as it was) or `summary` (a short note:
  done, needs you, next; the details folded underneath).
- `ask_first`: `off` or `when_unclear` (an agent may come back with at most
  three questions before it starts a task or writes a plan).

Settings > General changes them. This step only stores the choice; later
steps read it. Deleting this module means removing its calls in main.py.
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
    except OSError:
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
