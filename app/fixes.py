"""The Log in / Start buttons: how to get something the hub uses going again,
from config/fixes.yaml. A button opens a window on the hub's computer and runs
that one fixed command there; nothing here takes a command from a request.
Deleting this module, app/routes/fixes.py or the config file removes the buttons.
"""

import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from app import launch
from app.adapters.base import check_command
from app.settings import ROOT

FIXES_FILE = ROOT / "config" / "fixes.yaml"
CHECK_TIMEOUT_S = 15

services: dict[str, bool] = {}      # an entry with a check of its own (github) -> up


class FixError(Exception):
    """The window could not be opened; the message is shown by the button."""


@dataclass
class Fix:
    label: str
    run: list[str]
    check: list[str] = field(default_factory=list)
    running: list[str] = field(default_factory=list)
    problem: str = ""


def load(path: Path | None = None) -> dict[str, Fix]:
    """Every usable entry; {} when the file is missing or unreadable."""
    try:
        data = yaml.safe_load((path or FIXES_FILE).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        return {}
    found = {}
    for name, entry in (data.items() if isinstance(data, dict) else ()):
        if isinstance(entry, dict) and _command(entry, "run"):
            found[str(name)] = Fix(str(entry.get("label") or "Start"), _command(entry, "run"), _command(entry, "check"),
                                   _command(entry, "running"), str(entry.get("problem") or ""))
    return found


def _command(entry: dict, key: str) -> list[str]:
    parts = entry.get(key)
    return [str(part) for part in parts] if isinstance(parts, list) else []


def get(name: str) -> Fix | None:
    """The entry, if its program is on this computer."""
    fix = load().get(name)
    return fix if fix and shutil.which(fix.run[0]) else None


def check_service(name: str) -> bool:
    """Run a service's own check and remember the answer."""
    fix = load().get(name)
    services[name] = bool(fix and fix.check and check_command(fix.check[0], fix.check[1:], CHECK_TIMEOUT_S))
    return services[name]


def check_services() -> None:
    """Every entry with a check of its own whose program is installed."""
    names = [name for name, fix in load().items() if fix.check and shutil.which(fix.check[0])]
    for gone in set(services) - set(names):
        services.pop(gone, None)
    for name in names:
        check_service(name)


def open_window(fix: Fix) -> None:
    """Run the command in a window of its own that outlives the hub."""
    program = shutil.which(fix.run[0])
    if program is None:
        raise FixError(f"{fix.run[0]} was not found on this computer.")
    if fix.running and check_command(fix.running[0], fix.running[1:], CHECK_TIMEOUT_S):
        raise FixError(fix.problem or "It is already running.")
    if sys.platform != "win32":
        raise FixError(f"Run this in a terminal: {' '.join(fix.run)}")
    try:
        launch.start_console(["powershell.exe", "-NoProfile", "-NoExit", "-Command",
                              powershell_line([program, *fix.run[1:]])], Path.home(), outlive=True)
    except OSError as exc:
        raise FixError(f"Could not open a window: {exc}") from None


def powershell_line(command: list[str]) -> str:
    """The command as one PowerShell line, each part quoted literally."""
    return "& " + " ".join("'" + part.replace("'", "''") + "'" for part in command)
