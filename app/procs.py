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
# Add to creationflags for a child that `ProcessTree` will hold: on Windows
# it starts suspended, so nothing it starts can slip out before it is in the job.
TREE_FLAGS = 0x00000004 if sys.platform == "win32" else 0     # CREATE_SUSPENDED


def is_running(program: str) -> bool:
    """Whether any process of this name ("git") runs on this PC; True if
    that can't be told."""
    windows = sys.platform == "win32"
    args = ["tasklist", "/NH", "/FI", f"IMAGENAME eq {program}.exe"] if windows else ["pgrep", "-x", program]
    try:
        done = subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=10,
                              creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return True
    if windows:
        return done.returncode != 0 or f"{program}.exe" in done.stdout.lower()
    return done.returncode != 1     # 1: none


def tree_options() -> dict:
    """Popen options that put the child where `ProcessTree` can reach its
    whole tree: off Windows, a session (process group) of its own. Pass
    TREE_FLAGS too."""
    return {} if sys.platform == "win32" else {"start_new_session": True}


class ProcessTree:
    """A started child and everything it starts. On Windows the child goes in
    a Job Object, which its descendants join; elsewhere its process group.
    The job does not kill on close, so a server a run starts on purpose
    (ollama, ComfyUI) outlives a run that finishes normally."""

    def __init__(self, proc: subprocess.Popen):
        """Take a child started with tree_options() and TREE_FLAGS; on
        Windows, put it in the job, then let it run. Raises OSError, with
        the child ended, if Windows refuses either step: a child outside
        the job could not be stopped reliably."""
        self.proc = proc
        self._job = None
        if sys.platform == "win32":
            try:
                self._job = _job_for(proc)
            except OSError:
                proc.kill()
                proc.wait()
                for pipe in (proc.stdin, proc.stdout, proc.stderr):
                    if pipe:
                        pipe.close()
                raise

    def kill(self) -> None:
        """End the child and all its descendants. Never raises."""
        if sys.platform != "win32":
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except OSError:
                pass
        elif self._job is not None:
            _kernel32().TerminateJobObject(self._job, 1)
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
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    ntdll = ctypes.WinDLL("ntdll")
    ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
    ntdll.NtResumeProcess.restype = ctypes.c_long
    k32.resume_process = ntdll.NtResumeProcess
    return k32


def _job_for(proc: subprocess.Popen):
    """Put the suspended proc in a new Job Object, then resume it. Returns
    the job; raises OSError (proc left suspended) if Windows refuses."""
    import ctypes

    k32 = _kernel32()
    handle = int(proc._handle)      # Popen's own handle: full access
    job = k32.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    if not k32.AssignProcessToJobObject(job, handle):
        error = ctypes.WinError(ctypes.get_last_error())
        k32.CloseHandle(job)
        raise error
    status = k32.resume_process(handle)
    if status != 0:
        k32.CloseHandle(job)
        raise OSError(f"could not resume the process (NTSTATUS {status & 0xFFFFFFFF:#x})")
    return job
