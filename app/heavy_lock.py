"""One heavy local job at a time, shared with agent-kit.

Qwen (Ollama), ComfyUI and Blender share the laptop's GPU and RAM; running
two at once can freeze it. agent-kit's `ak-qwen`, `ak-comfy` and
`ak-blender` take a machine-wide lock, and so do the hub's runs of the
adapters and tools that set `heavy_job` (the same names: qwen, comfy,
blender). A second job waits for the first instead of running beside it.

The lock is agent-kit's no-flock form (Git Bash on Windows): the folder
`<temp>/agent-kit/heavy.lockdir`. Creating a folder is atomic, so whoever
creates it holds it; removing it releases it. `heavy.info` beside it says
who holds it.

Git Bash pids are not Windows pids. An ak-* script that found a Windows pid
in the folder's `pid` file would think its owner dead and take the lock, so
the hub never writes `pid`; with no pid the script waits. The hub writes
`hub.pid` instead, so a lock left by a hub that died is cleared by the next
hub job. A lock left by a dead ak-* script is cleared by the next ak-*
script; the hub can't check that pid, so it waits up to `wait_minutes`.

Settings: `heavy_jobs` in config/settings.yaml. Deleting this module means
removing its callers (runs.py, mcp_server.py, plain_change.py) and nothing else.
"""

import json
import os
import shutil
import sys
import tempfile
import time
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import yaml

from app import stopping
from app.adapters.base import RunResult, make_result
from app.settings import SETTINGS_FILE, read_config
from app.tools.base import Tool

LOCK_BUSY = "waiting for the local GPU lock"      # in the error of a run that never started
EXIT_LOCK_TIMEOUT = 4           # the same code ak-* scripts exit with
POLL_S = 2.0


@dataclass
class LockConfig:
    enabled: bool = True
    lock_dir: Path = field(default_factory=lambda: Path(tempfile.gettempdir()) / "agent-kit")
    wait_s: float = 30 * 60
    ollama_url: str = "http://localhost:11434"
    comfyui_url: str = "http://127.0.0.1:8188"


def load_config(path: Path = SETTINGS_FILE) -> LockConfig:
    """`heavy_jobs` from the settings file; defaults for anything missing."""
    config = LockConfig()
    try:
        raw = read_config(path).get("heavy_jobs") or {}
    except (OSError, yaml.YAMLError, AttributeError):
        return config
    if not isinstance(raw, dict):
        return config
    if raw.get("enabled") is not None:
        config.enabled = bool(raw["enabled"])
    if raw.get("lock_dir"):
        config.lock_dir = Path(str(raw["lock_dir"])).expanduser()
    if raw.get("wait_minutes") is not None:
        config.wait_s = float(raw["wait_minutes"]) * 60
    for key in ("ollama_url", "comfyui_url"):
        if isinstance(raw.get(key), str) and raw[key].strip():
            setattr(config, key, raw[key].strip().rstrip("/"))
    return config


class LockTimeout(Exception):
    """The lock stayed held for longer than the configured wait."""


class LockStopped(Exception):
    """The run waiting for the lock was asked to stop (RV7)."""


class HeavyLock:
    """`with HeavyLock("comfy", config):` holds the lock for the block."""

    def __init__(self, job: str, config: LockConfig, sleep: Callable[[float], None] | None = None,
                 clock: Callable[[], float] | None = None):
        self.job, self.config = job, config
        self.sleep, self.clock = sleep or time.sleep, clock or time.monotonic
        self.dir = config.lock_dir / "heavy.lockdir"
        self.waited_s = 0.0
        self.waited_for = ""        # heavy.info when this job had to wait

    def __enter__(self) -> "HeavyLock":
        self.config.lock_dir.mkdir(parents=True, exist_ok=True)
        start = self.clock()
        while True:
            if stopping.asked():
                raise LockStopped
            try:
                self.dir.mkdir()
                break
            except FileExistsError:
                if self._clear_dead_hub_lock():
                    continue
                if not self.waited_for:
                    self.waited_for = self.holder()
                if self.clock() - start >= self.config.wait_s:
                    raise LockTimeout(self.waited_for)
                self.sleep(POLL_S)
        self.waited_s = self.clock() - start
        (self.dir / "hub.pid").write_text(str(os.getpid()), encoding="utf-8")
        since = datetime.now().strftime("%H:%M:%S")
        (self.config.lock_dir / "heavy.info").write_text(
            f"{self.job} (Agent Hub, pid {os.getpid()}, since {since})\n", encoding="utf-8")
        return self

    def __exit__(self, *exc) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def holder(self) -> str:
        try:
            return (self.config.lock_dir / "heavy.info").read_text(encoding="utf-8").strip() or "unknown"
        except OSError:
            return "unknown"

    def _clear_dead_hub_lock(self) -> bool:
        """Remove the lock if a hub process holds it and is gone. True if removed."""
        try:
            pid = int((self.dir / "hub.pid").read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return False            # an ak-* script's lock, or one being set up
        if pid_alive(pid):
            return False
        shutil.rmtree(self.dir, ignore_errors=True)
        return True


def run_with_lock(runner, text: str, workdir: Path, config: LockConfig | None = None) -> RunResult:
    """runner.run(text, workdir), under the lock when the runner sets
    `heavy_job`. A run that waits says so first in its output; one that
    waits too long fails with exit code 4 and is not run."""
    job = getattr(runner, "heavy_job", "")
    config = config or load_config()
    if not job or not config.enabled:
        return runner.run(text, workdir)
    lock = HeavyLock(job, config)
    started = datetime.now(timezone.utc)
    try:
        with lock:
            if stopping.asked():        # while it took the lock
                raise LockStopped
            free_others(job, config)
            result = runner.run(text, workdir)
    except (LockTimeout, LockStopped) as exc:
        code, why = (stopping.EXIT_STOPPED, "Stopped while waiting for the local GPU lock.") if isinstance(
            exc, LockStopped) else (EXIT_LOCK_TIMEOUT, f"Gave up after {round(config.wait_s / 60)} min "
                                                       f"{LOCK_BUSY} (held by: {exc}).")
        result = make_result(getattr(runner, "name", job), started, code, "", f"{why} Not run.")
        if isinstance(runner, Tool):
            result.command = f"{runner.executable} (not run: the local GPU lock stayed busy)"
        return result
    if lock.waited_for:
        note = f"Waited {round(lock.waited_s)} s for the local GPU lock (held by: {lock.waited_for})."
        result.stdout = f"{note}\n\n{result.stdout}".rstrip() + "\n"
    return result


def free_others(job: str, config: LockConfig) -> None:
    """Ask the other local tools to unload their models, as ak-* scripts do.
    Best effort: a tool that isn't running is skipped."""
    if job != "qwen":
        try:
            models = json.loads(_http(f"{config.ollama_url}/api/ps") or b"{}").get("models") or []
            for model in models:
                _http(f"{config.ollama_url}/api/generate",
                      {"model": model.get("name", ""), "keep_alive": 0})
        except (OSError, ValueError, AttributeError):
            pass
    if job != "comfy":
        try:
            _http(f"{config.comfyui_url}/free", {"unload_models": True, "free_memory": True})
        except (OSError, ValueError):
            pass


def _http(url: str, body: dict | None = None) -> bytes:
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=5) as response:
        return response.read()


def pid_alive(pid: int) -> bool:
    """True if a process with this (Windows or POSIX) pid is running."""
    if sys.platform == "win32":
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel32.CloseHandle(handle)
        return bool(ok) and code.value == 259               # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
