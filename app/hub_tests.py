"""The hub's own tests after each Hub Maintenance run (M4a, .ai/plans/self-maintenance.md).

After a run in Hub Maintenance (a plan's steps too: runs.execute_run emits
`run_committed` with the commit the run left) the hub runs its test suite
(`pytest -q`) on that commit, in a throwaway detached worktree of it, so a
task started meanwhile can't change the files under the tests. One suite at
a time; a commit already tested isn't tested again. The result is kept
beside the run's other records (runs/<id>-tests.json, which never enter
git) and `passed()` tells Merge into the hub (M4b) whether a commit passed.

Deleting this file and its listener in main.py leaves runs as they were.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from app.procs import NO_WINDOW, TREE_FLAGS, ProcessTree, tree_options

TIMEOUT_S = 60 * 60     # the whole suite took 19 minutes on the laptop (2026-12-13)
TAIL_LINES = 60
SUFFIX = "-tests.json"
PREFIX = "agenthub-tests-"          # the throwaway checkouts' folders, in the temp folder
_one_at_a_time = threading.Lock()


def python_exe() -> str:
    """The hub's own Python. run.bat starts the hub with pythonw.exe, which
    has no console: the tests use python.exe beside it when it is there."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").is_file():
        return str(exe.parent / "python.exe")
    return str(exe)


def result_for(folder: Path, commit: str) -> dict | None:
    """The newest well-formed recorded result for this commit, or None."""
    found = None
    for path in sorted((folder / "runs").glob(f"*{SUFFIX}"), key=_run_number):
        try:
            result = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if _well_formed(result) and result["commit"] == commit:
            found = result
    return found


def passed(folder: Path, commit: str) -> bool:
    result = result_for(folder, commit)
    return result is not None and result["passed"] is True


def run_tests(folder: Path, run_id: int, commit: str) -> dict:
    """Test `commit`, record it for `run_id` and return it: {"commit",
    "passed", "summary", "tail"} plus "earlier": True when that commit
    already had a result (nothing was run again). A failing suite is a
    result; git trouble raises subprocess.SubprocessError or OSError."""
    with _one_at_a_time:            # saved before the next one looks for it
        earlier = result_for(folder, commit)
        if earlier is not None:
            result = {**earlier, "earlier": True}
        else:
            result = {"commit": commit, **_suite(folder, commit)}
        _save(folder, run_id, {k: v for k, v in result.items() if k != "earlier"})
    return result


def note(result: dict) -> str:
    """The line the run page shows."""
    short = result["commit"][:7]
    if result.get("earlier"):
        return f"Hub tests: {short} was already tested: {result['summary']}"
    word = "passed" if result["passed"] else "FAILED"
    return f"Hub tests {word} on {short}: {result['summary']}"


def clean_up(folder: Path) -> None:
    """Remove throwaway checkouts a stopped hub left behind (its suite was
    cut off). Only while no suite runs. Never raises."""
    if not _one_at_a_time.acquire(blocking=False):
        return
    try:
        _clean_up(folder)
    except (OSError, subprocess.SubprocessError):
        pass
    finally:
        _one_at_a_time.release()


def _clean_up(folder: Path) -> None:
    temp = Path(tempfile.gettempdir()).resolve()
    listed = _git(folder, "worktree", "list", "--porcelain").stdout
    for line in listed.splitlines():
        if not line.startswith("worktree "):
            continue
        path = Path(line[len("worktree "):]).resolve()
        scratch = path.parent
        if scratch.parent == temp and scratch.name.startswith(PREFIX):
            _git(folder, "worktree", "remove", "--force", str(path), check=False)
            shutil.rmtree(scratch, ignore_errors=True)
    _git(folder, "worktree", "prune", check=False)


def _suite(folder: Path, commit: str) -> dict:
    _clean_up(folder)
    scratch = Path(tempfile.mkdtemp(prefix=PREFIX))
    checkout = scratch / "hub"
    try:
        _git(folder, "worktree", "add", "--detach", str(checkout), commit)
        out, code = _pytest(checkout)
        if code is None:
            return {"passed": False, "summary": f"stopped after {TIMEOUT_S // 60} minutes",
                    "tail": _tail(out)}
        lines = [line for line in out.splitlines() if line.strip()]
        return {"passed": code == 0, "summary": _summary(lines) or f"pytest exited with {code}",
                "tail": _tail(out)}
    finally:
        _git(folder, "worktree", "remove", "--force", str(checkout), check=False)
        shutil.rmtree(scratch, ignore_errors=True)


def _pytest(checkout: Path) -> tuple[str, int | None]:
    """pytest's output and exit code; None when it ran out of time, and then
    everything it started is ended too (a child holding the pipe open would
    otherwise keep the wait going)."""
    proc = subprocess.Popen([python_exe(), "-m", "pytest", "-q", "-p", "no:cacheprovider"],
                            cwd=checkout, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                            env=_env(), creationflags=NO_WINDOW | TREE_FLAGS, **tree_options())
    tree = ProcessTree(proc)
    try:
        try:
            out, _ = proc.communicate(timeout=TIMEOUT_S)
            return out, proc.returncode
        except subprocess.TimeoutExpired:
            tree.kill()
            out, _ = proc.communicate()
            return out, None
    finally:
        tree.close()


def _summary(lines: list[str]) -> str:
    """pytest -q's last line, e.g. "1720 passed in 312.04s", without the
    "=" padding it gets when something failed."""
    for line in reversed(lines):
        text = line.strip().strip("=").strip()
        if " passed" in text or " failed" in text or " error" in text or "no tests ran" in text:
            return text
    return ""


def _tail(out: str) -> str:
    return "\n".join([line for line in out.splitlines() if line.strip()][-TAIL_LINES:])


def _well_formed(result) -> bool:
    return (isinstance(result, dict) and isinstance(result.get("commit"), str)
            and isinstance(result.get("passed"), bool) and isinstance(result.get("summary"), str))


def _env() -> dict:
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)     # the checkout's own app/, never the running hub's
    return env


def _save(folder: Path, run_id: int, result: dict) -> None:
    runs = folder / "runs"
    runs.mkdir(exist_ok=True)
    (runs / f"{run_id}{SUFFIX}").write_text(json.dumps(result, indent=1), encoding="utf-8")


def _run_number(path: Path) -> int:
    number = path.name[: -len(SUFFIX)]
    return int(number) if number.isdigit() else -1


def _git(folder: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True,
                          check=check, timeout=120, creationflags=NO_WINDOW)
