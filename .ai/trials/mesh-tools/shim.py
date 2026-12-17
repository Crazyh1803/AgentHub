"""Timing shim for one trial tool (MT3, .ai/plans/mesh-tools.md).

The runner puts a folder first on the agent's PATH holding `<tool>` (sh, for
Git Bash) and `<tool>.cmd` that both call

    python shim.py <tool> <real executable> <args...>

The shim runs the real program with the same stdin, stdout, stderr and exit
code, and appends one JSON line to $TRIAL_TOOL_LOG: how long the program ran
and, for Blender, how long it waited for the machine-wide heavy-job lock
(the wait is not counted as tool time). A call running past
$TRIAL_TOOL_TIMEOUT_S is stopped with exit code 124.

The shim marks itself and the tool in the run's `running/` folder (procs.py),
so the runner can stop exactly these if the run ends with them still going.
"""

import json
import os
import subprocess
import sys
import time
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import procs  # noqa: E402

HEAVY = {"blender"}         # tools that share the GPU with ComfyUI and Qwen


def lock_for(tool: str):
    if tool not in HEAVY:
        return nullcontext()
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))   # the hub repo
    from app.heavy_lock import HeavyLock, load_config
    return HeavyLock(tool, load_config())


def stop_tree(proc: subprocess.Popen) -> bool:
    """Stop the tool and anything it started (sculta.cmd runs node). Safe by
    pid: this Popen still holds the process, so its pid can't be reused yet."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        proc.kill()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        return False
    return True


def main() -> int:
    tool, executable, args = sys.argv[1], sys.argv[2], sys.argv[3:]
    log = os.environ.get("TRIAL_TOOL_LOG")
    running = Path(log).with_name("running") if log else None
    me = procs.mark(running, os.getpid(), sys.executable) if running else None   # before any lock wait
    limit = float(os.environ.get("TRIAL_TOOL_TIMEOUT_S") or 0) or None
    lock = lock_for(tool)
    timed_out, code, seconds = False, 1, 0.0
    try:
        with lock:
            start = time.monotonic()
            proc = subprocess.Popen([executable, *args])
            mark = procs.mark(running, proc.pid, executable) if running else None
            ended = False
            try:
                code = proc.wait(timeout=limit)
                ended = True
            except subprocess.TimeoutExpired:
                # A hung tool would otherwise use up the whole run: stop it, say so.
                timed_out, code = True, 124
                ended = stop_tree(proc)
                print(f"trial: {tool} stopped after {limit:.0f} s (the per-command limit)"
                      + ("" if ended else "; it could not be stopped"), file=sys.stderr)
            except BaseException:
                # The shim itself is being stopped: don't leave the tool behind.
                ended = stop_tree(proc)
                raise
            finally:
                if mark and ended:        # a marker stays while its process may live
                    mark.unlink(missing_ok=True)
            seconds = time.monotonic() - start
    finally:
        if me:
            me.unlink(missing_ok=True)
    if log:
        line = {"tool": tool, "args": args, "at": datetime.now().isoformat(timespec="seconds"),
                "seconds": round(seconds, 3), "waited_s": round(getattr(lock, "waited_s", 0.0), 3),
                "rc": code, "timed_out": timed_out}
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
