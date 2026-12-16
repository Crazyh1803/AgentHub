"""Timing shim for one trial tool (MT3, .ai/plans/mesh-tools.md).

The runner puts a folder first on the agent's PATH holding `<tool>` (sh, for
Git Bash) and `<tool>.cmd` that both call

    python shim.py <tool> <real executable> <args...>

The shim runs the real program with the same stdin, stdout, stderr and exit
code, and appends one JSON line to $TRIAL_TOOL_LOG: how long the program ran
and, for Blender, how long it waited for the machine-wide heavy-job lock
(the wait is not counted as tool time). A call running past
$TRIAL_TOOL_TIMEOUT_S is stopped with exit code 124.
"""

import json
import os
import subprocess
import sys
import time
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path

HEAVY = {"blender"}         # tools that share the GPU with ComfyUI and Qwen


def lock_for(tool: str):
    if tool not in HEAVY:
        return nullcontext()
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))   # the hub repo
    from app.heavy_lock import HeavyLock, load_config
    return HeavyLock(tool, load_config())


def kill(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    else:
        proc.kill()


def main() -> int:
    tool, executable, args = sys.argv[1], sys.argv[2], sys.argv[3:]
    lock = lock_for(tool)
    log = os.environ.get("TRIAL_TOOL_LOG")
    with lock:
        start = time.monotonic()
        proc = subprocess.Popen([executable, *args])
        # Programs started from Git Bash are outside Claude's Windows process
        # tree, so a timed-out run can't reach them with taskkill /T: leave the
        # pid where the runner looks for it.
        mark = Path(log).with_name("running") / str(proc.pid) if log else None
        if mark:
            mark.parent.mkdir(exist_ok=True)
            mark.touch()
        limit = float(os.environ.get("TRIAL_TOOL_TIMEOUT_S") or 0) or None
        timed_out = False
        try:
            code = proc.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            # A hung tool would otherwise use up the whole run: stop it, say so.
            timed_out, code = True, 124
            kill(proc)
            print(f"trial: {tool} stopped after {limit:.0f} s (the per-command limit)", file=sys.stderr)
        except BaseException:
            # The shim itself is being stopped (Claude's Bash time-out): don't
            # leave the tool running behind it.
            kill(proc)
            raise
        finally:
            if mark:
                mark.unlink(missing_ok=True)
        seconds = time.monotonic() - start
    if log:
        line = {"tool": tool, "args": args, "at": datetime.now().isoformat(timespec="seconds"),
                "seconds": round(seconds, 3), "waited_s": round(getattr(lock, "waited_s", 0.0), 3),
                "rc": code, "timed_out": timed_out}
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps(line) + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
