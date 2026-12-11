"""Make it an Android / Windows app (T4, Dan 2026-12-10).

config/build_targets.yaml lists, per target and kind of app (launch.app_kind()),
the ways to do it, each with a fixed agent brief. When there is more than one
way, the local model (Qwen, free) recommends one with a one-line reason before
the confirm; Dan can pick another. The chosen way becomes an agent task.

Deletable: without this module (or its config file) the Build menu's
"Make it ..." items stay greyed out, as in T3.
"""

import json
import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from app.settings import ROOT

FILE = ROOT / "config" / "build_targets.yaml"
TARGETS = {"android": "Android", "windows": "Windows"}
MAX_NAMES = 40          # top-level names shown to Qwen
MAX_REASON = 200


DONE = "When it builds, the hub's Build menu will show the build button."


@dataclass
class Way:
    id: str
    label: str
    about: str
    brief: str
    done: str = DONE        # what Dan does after it (the recipe's done:, else DONE)


@dataclass
class Pick:
    way: str            # a Way.id
    reason: str
    by_qwen: bool


def ways(target: str, kind: str | None, path: Path | None = None) -> list[Way]:
    """The ways to make a `kind` app run on `target`, in the file's order;
    [] for an unknown target or kind, or an unreadable file."""
    try:
        data = yaml.safe_load((path or FILE).read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeError, yaml.YAMLError):
        return []
    if not isinstance(data, dict):
        return []
    entries = (data.get(target) or {}).get(kind) if isinstance(data.get(target), dict) else None
    if not isinstance(entries, dict):
        return []
    found = []
    for way_id, entry in entries.items():
        if isinstance(entry, dict) and isinstance(entry.get("brief"), str) and entry["brief"].strip():
            done = entry.get("done")
            found.append(Way(str(way_id), str(entry.get("label") or way_id), str(entry.get("about") or ""),
                             entry["brief"].strip(),
                             done.strip() if isinstance(done, str) and done.strip() else DONE))
    return found


def question(target: str, kind: str, options: list[Way], folder: Path) -> str:
    """What Qwen is asked: which way suits this project, as `<id> - <reason>`."""
    lines = [f"A {kind} app should also run on {TARGETS[target]}. Which way suits it best?", "", "Ways:"]
    lines += [f"- {way.id}: {way.label}. {way.about}" for way in options]
    lines += ["", "The project:", summary(folder), "",
              "Reply with one line only: the way's id, a dash, and one short reason for this project.",
              f"Example: {options[0].id} - <reason>"]
    return "\n".join(lines)


def summary(folder: Path) -> str:
    """What the project is made of, short: its top-level names and package.json's dependencies."""
    try:
        names = sorted(p.name + ("/" if p.is_dir() else "") for p in folder.iterdir()
                       if not p.name.startswith(".") and p.name not in {"node_modules", "runs"})
    except OSError:
        names = []
    text = "Files: " + ", ".join(names[:MAX_NAMES]) + (" ..." if len(names) > MAX_NAMES else "")
    try:
        package = json.loads((folder / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        package = None
    if isinstance(package, dict):
        deps = [name for key in ("dependencies", "devDependencies")
                if isinstance(package.get(key), dict) for name in package[key]]
        text += "\npackage.json dependencies: " + (", ".join(deps[:MAX_NAMES]) or "none")
    return text


def read_pick(answer: str, options: list[Way]) -> Pick | None:
    """Qwen's answer as a Pick: the first line that starts with one of the ways."""
    ids = {way.id.lower(): way.id for way in options}
    for line in answer.strip().splitlines():
        match = re.match(r"^\W*([A-Za-z0-9_]+)\W*\s*[-:–—]\s*(.+)$", line.strip())
        if match and match.group(1).lower() in ids:
            reason = re.sub(r"\s+", " ", match.group(2)).strip()[:MAX_REASON]
            return Pick(ids[match.group(1).lower()], reason, True)
    return None             # (any line may hold it: the GPU lock may add one before the answer)


def default_pick(options: list[Way], why: str) -> Pick:
    return Pick(options[0].id, why, False)


def task(target: str, way: Way) -> dict:
    """The agent task form for that way (agent auto: routing picks one)."""
    title = f"Make it {'an' if target == 'android' else 'a'} {TARGETS[target]} app ({way.label})"
    rules = (f"\n\n{way.done} "
             "Don't sign anything, publish anything or install system software; "
             "if something like that is needed, say so in your report.")
    return {"title": title, "description": way.brief + rules, "type": "code", "agent": "auto",
            "model": "", "follows": "", "quality": ""}
