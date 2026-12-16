"""Tool processes a trial run started, and stopping only those.

The shim leaves a marker file `<pid>@<image name>` in the run's `running/`
folder for itself (before it waits for the Blender lock) and for the tool it
starts, and removes each marker once that process has ended. Programs started
from Git Bash are outside Claude's Windows process tree, so when a run is
stopped, or ends with something still going, the runner stops what is still
marked. A marker is honoured only while its pid still belongs to a process of
that image name, so a reused pid is never touched, and nothing unmarked
(another Blender job, another trial) is ever stopped.
"""

import csv
import io
import os
import subprocess
import time
from pathlib import Path


def mark(folder: Path, pid: int, image: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    name = Path(image).name.lower()
    if name.endswith((".cmd", ".bat")):   # a batch file runs as cmd.exe (sculta.cmd)
        name = "cmd.exe"
    path = folder / f"{pid}@{name}"
    path.touch()
    return path


def image_of(pid: int) -> str | None:
    """The running process's image name (lower case), or None if it's gone."""
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except OSError:
            return None
        return Path(os.readlink(f"/proc/{pid}/exe")).name.lower() if Path(f"/proc/{pid}/exe").exists() else ""
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                         capture_output=True, text=True).stdout
    for row in csv.reader(io.StringIO(out)):
        if len(row) > 1 and row[1].strip() == str(pid):
            return row[0].strip().lower()
    return None


def stop(pid: int, wait_s: float = 10.0) -> bool:
    """Stop a process and its children; True once it is gone."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True)
    else:
        try:
            os.kill(pid, 9)
        except OSError:
            pass
    end = time.monotonic() + wait_s
    while time.monotonic() < end:
        if image_of(pid) is None:
            return True
        time.sleep(0.2)
    return image_of(pid) is None


def stop_marked(folder: Path) -> dict:
    """Stop every still-running marked process: {"stopped": [...], "failed": [...]}.
    Markers of processes that are gone (or whose pid now belongs to another
    program) are removed; a marker stays if stopping failed."""
    stopped, failed = [], []
    if not folder.is_dir():
        return {"stopped": stopped, "failed": failed}
    for marker in sorted(folder.iterdir()):
        pid_text, _, image = marker.name.partition("@")
        if not pid_text.isdigit():
            continue
        pid = int(pid_text)
        now = image_of(pid)
        if now is None or (image and now != image):
            marker.unlink(missing_ok=True)
            continue
        if stop(pid):
            stopped.append(pid)
            marker.unlink(missing_ok=True)
        else:
            failed.append(pid)
    return {"stopped": stopped, "failed": failed}
