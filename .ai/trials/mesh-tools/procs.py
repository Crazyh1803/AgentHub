"""Tool processes a trial run started, and stopping only those.

The shim leaves a marker file `<pid>@<image name>@<start time>` in the run's
`running/` folder for itself (before it waits for the Blender lock) and for
the tool it starts, and removes each marker once that process has ended.
Programs started from Git Bash are outside Claude's Windows process tree, so
when a run ends with something still going, the runner stops what is still
marked.

A marker names one process exactly: its pid, image name and start time. On
Windows the runner opens that pid, checks the start time on the open handle
and terminates through the same handle, so a pid Windows has since given to
another process (even of the same program) is never touched, and nothing
unmarked (another Blender job, another trial) is ever stopped.
"""

import os
import time
from pathlib import Path

if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    _k32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    _k32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
    _k32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    _k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    _k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _k32.QueryFullProcessImageNameW.argtypes = (wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                                 ctypes.POINTER(wintypes.DWORD))
    _QUERY, _TERMINATE, _SYNC = 0x1000, 0x0001, 0x00100000
    _STILL_ACTIVE, _WAIT_OBJECT_0 = 259, 0


def _image_name(image: str) -> str:
    name = Path(image).name.lower()
    return "cmd.exe" if name.endswith((".cmd", ".bat")) else name   # a batch file runs as cmd.exe


class _Proc:
    """An open handle to one process (Windows), or just its pid elsewhere."""

    def __init__(self, pid: int):
        self.pid, self.handle = pid, None
        if os.name == "nt":
            self.handle = _k32.OpenProcess(_QUERY | _TERMINATE | _SYNC, False, pid) or None

    def __enter__(self) -> "_Proc":
        return self

    def __exit__(self, *exc) -> None:
        if self.handle:
            _k32.CloseHandle(self.handle)

    def alive(self) -> bool:
        if os.name != "nt":
            try:
                state = Path(f"/proc/{self.pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
            except (OSError, IndexError):
                return False
            return state != "Z"                 # a zombie has already exited
        if not self.handle:
            return False
        code = wintypes.DWORD()
        return bool(_k32.GetExitCodeProcess(self.handle, ctypes.byref(code))) and code.value == _STILL_ACTIVE

    def started(self) -> int:
        """Start time as a number (Windows FILETIME; Linux clock ticks)."""
        if os.name != "nt":
            try:
                return int(Path(f"/proc/{self.pid}/stat").read_text().rsplit(")", 1)[1].split()[19])
            except (OSError, IndexError, ValueError):
                return 0
        times = [wintypes.FILETIME() for _ in range(4)]
        if not self.handle or not _k32.GetProcessTimes(self.handle, *map(ctypes.byref, times)):
            return 0
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime

    def image(self) -> str:
        if os.name != "nt":
            try:
                return Path(os.readlink(f"/proc/{self.pid}/exe")).name.lower()
            except OSError:
                return ""
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if not self.handle or not _k32.QueryFullProcessImageNameW(self.handle, 0, buf, ctypes.byref(size)):
            return ""
        return Path(buf.value).name.lower()

    def terminate(self, wait_s: float) -> bool:
        if os.name != "nt":
            try:
                os.kill(self.pid, 9)
            except OSError:
                pass
            end = time.monotonic() + wait_s
            while time.monotonic() < end and self.alive():
                time.sleep(0.1)
            return not self.alive()
        if not self.handle:
            return True
        _k32.TerminateProcess(self.handle, 1)
        return _k32.WaitForSingleObject(self.handle, int(wait_s * 1000)) == _WAIT_OBJECT_0


def mark(folder: Path, pid: int, image: str) -> Path:
    """A marker naming this exact process."""
    folder.mkdir(parents=True, exist_ok=True)
    with _Proc(pid) as p:
        path = folder / f"{pid}@{_image_name(image)}@{p.started()}"
    path.touch()
    return path


def stop_marked(folder: Path, wait_s: float = 10.0) -> dict:
    """Stop every still-running marked process: {"stopped": [...], "failed": [...]}.
    A marker whose process is gone, or whose pid now belongs to another
    process, is removed; a marker stays if stopping failed."""
    stopped, failed = [], []
    if not folder.is_dir():
        return {"stopped": stopped, "failed": failed}
    for marker in sorted(folder.iterdir()):
        parts = marker.name.split("@")
        if len(parts) != 3 or not parts[0].isdigit():
            continue
        pid, image, started = int(parts[0]), parts[1], parts[2]
        with _Proc(pid) as p:
            same = p.alive() and p.image() == image and str(p.started()) == started
            if not same:
                marker.unlink(missing_ok=True)
                continue
            if p.terminate(wait_s):
                stopped.append(pid)
                marker.unlink(missing_ok=True)
            else:
                failed.append(pid)
    return {"stopped": stopped, "failed": failed}
