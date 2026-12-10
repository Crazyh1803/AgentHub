"""Running console programs without a console window, and stopping them.

The desktop hub runs under pythonw, which has no console, so on Windows
every console program it starts (git, gh, claude, ollama...) would open a
window of its own. Pass `creationflags=NO_WINDOW` to subprocess calls; the
program's own children share its hidden console, so they stay hidden too.
Not for things meant to be seen (a game, an editor: app/launch.py).

`ProcessTree` stops a program together with everything it started (npm's
node, gradlew's java, an agent's tools): killing only the direct child
leaves grandchildren holding its output pipes, so the run never ends.
"""

import functools
import os
import signal
import subprocess
import sys

NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


def tree_options() -> dict:
    """Popen options that put the child where `ProcessTree` can reach its
    whole tree: off Windows, a session (process group) of its own."""
    return {} if sys.platform == "win32" else {"start_new_session": True}


class ProcessTree:
    """A started child and everything it starts. On Windows the child goes in
    a Job Object, which its descendants join; elsewhere its process group.
    The job does not kill on close, so a server a run starts on purpose
    (ollama, ComfyUI) outlives a run that finishes normally."""

    def __init__(self, proc: subprocess.Popen):
        self.proc = proc
        self._job = _job_for(proc) if sys.platform == "win32" else None

    def kill(self) -> None:
        """End the child and all its descendants. Never raises."""
        if sys.platform != "win32":
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except OSError:
                pass
        elif self._job is not None:
            _kernel32().TerminateJobObject(self._job, 1)
        else:   # not in a job (assignment refused): walk the tree by parent id
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(self.proc.pid)],
                capture_output=True, timeout=30, creationflags=NO_WINDOW,
            )
        try:
            self.proc.kill()
        except OSError:
            pass

    def close(self) -> None:
        if self._job is not None:
            _kernel32().CloseHandle(self._job)
            self._job = None


@functools.cache
def _kernel32():
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    return k32


def _job_for(proc: subprocess.Popen):
    """A new Job Object holding proc, or None if Windows refused one."""
    k32 = _kernel32()
    job = k32.CreateJobObjectW(None, None)
    if not job:
        return None
    process = k32.OpenProcess(0x0101, False, proc.pid)   # SET_QUOTA | TERMINATE
    assigned = bool(process) and k32.AssignProcessToJobObject(job, process)
    if process:
        k32.CloseHandle(process)
    if not assigned:
        k32.CloseHandle(job)
        return None
    return job
