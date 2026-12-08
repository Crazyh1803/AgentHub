"""Open a project's folder on this computer (W4): in the file manager, in
VS Code, or in a terminal. Only ever a project's own folder (main.py looks
it up by id; nothing here takes a path from a request). Deleting this module
removes the three buttons on the workbench cards.
"""

import shutil
import subprocess
import sys
from pathlib import Path

from app import launch

TARGETS = {"files": "Files", "vscode": "VS Code", "terminal": "Terminal"}


class OpenError(Exception):
    """The folder could not be opened; the message is shown on the card."""


def available() -> dict[str, bool]:
    """Which targets this computer has (VS Code may not be installed)."""
    return {"files": True, "vscode": _vscode() is not None, "terminal": True}


def open_folder(folder: Path, target: str) -> None:
    if target not in TARGETS:
        raise OpenError(f"Can't open a folder in {target!r}.")
    if not folder.is_dir():
        raise OpenError(f"There is no folder at {folder} (moved, or a drive not plugged in?).")
    folder = folder.resolve()
    try:
        if target == "files":
            _files(folder)
        elif target == "vscode":
            program = _vscode()
            if program is None:
                raise OpenError("VS Code was not found (its `code` command is not on PATH).")
            launch.start([program, str(folder)], folder)
        else:
            _terminal(folder)
    except OSError as exc:
        raise OpenError(f"Could not open {TARGETS[target]}: {exc}")


def _files(folder: Path) -> None:
    if sys.platform == "win32":
        launch.start(["explorer.exe", str(folder)], folder)
    elif sys.platform == "darwin":
        launch.start(["open", str(folder)], folder)
    else:
        launch.start(["xdg-open", str(folder)], folder)


def _vscode() -> str | None:
    """VS Code's own program. On Windows `code` is a .cmd script; starting
    Code.exe next to it keeps a folder name away from cmd.exe's parsing."""
    found = shutil.which("code")
    if found is None:
        return None
    path = Path(found)
    if path.suffix.lower() in (".cmd", ".bat"):
        exe = path.parent.parent / "Code.exe"
        return str(exe) if exe.is_file() else None
    return found


def _terminal(folder: Path) -> None:
    if sys.platform == "win32":
        wt = shutil.which("wt")
        if wt and ";" not in str(folder):      # wt reads ";" as "next command", even inside -d
            launch.start([wt, "-d", str(folder)], folder)
            return
        subprocess.Popen(["powershell.exe", "-NoExit"], cwd=folder,
                         creationflags=subprocess.CREATE_NEW_CONSOLE)
        return
    terminal = shutil.which("x-terminal-emulator") or shutil.which("gnome-terminal")
    if terminal is None:
        raise OpenError("No terminal program was found.")
    launch.start([terminal], folder)
