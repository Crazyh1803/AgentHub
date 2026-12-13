"""The hub's own tests after each Hub Maintenance run (M4a, .ai/plans/self-maintenance.md).

After a run in Hub Maintenance the hub runs its test suite (`pytest -q`) on
the commit the run left, in a throwaway detached worktree of that commit,
so a task started meanwhile can't change the files under the tests. One
suite at a time; a commit already tested isn't tested again. The result is
kept beside the run's other records (runs/<id>-tests.json, which never
enter git) and `passed()` tells Merge into the hub (M4b) whether the commit
on its branch passed.

Deleting this file and its call in main.py leaves runs as they were.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from app.procs import NO_WINDOW

TIMEOUT_S = 60 * 60     # the whole suite took 19 minutes on the laptop (2026-12-13)
TAIL_LINES = 60
SUFFIX = "-tests.json"
_one_at_a_time = threading.Lock()


def python_exe() -> str:
    """The hub's own Python. run.bat starts the hub with pythonw.exe, which
    has no console: the tests use python.exe beside it when it is there."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").is_file():
        return str(exe.parent / "python.exe")
    return str(exe)


def head(folder: Path) -> str:
    return _git(folder, "rev-parse", "HEAD").stdout.strip()


def result_for(folder: Path, commit: str) -> dict | None:
    """The newest recorded result for this commit, or None."""
    found = None
    for path in sorted((folder / "runs").glob(f"*{SUFFIX}"), key=_run_number):
        try:
            result = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if result.get("commit") == commit:
            found = result
    return found


def passed(folder: Path, commit: str) -> bool:
    result = result_for(folder, commit)
    return bool(result and result.get("passed"))


def run_tests(folder: Path, run_id: int) -> dict:
    """Test the commit `folder` is on, record it for `run_id` and return it:
    {"commit", "passed", "summary", "tail"} plus "earlier": True when that
    commit already had a result (nothing was run again). Raises nothing for
    a failing suite; git trouble raises subprocess.CalledProcessError or OSError."""
    commit = head(folder)
    with _one_at_a_time:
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


def _suite(folder: Path, commit: str) -> dict:
    scratch = Path(tempfile.mkdtemp(prefix="agenthub-tests-"))
    checkout = scratch / "hub"
    try:
        _git(folder, "worktree", "prune", check=False)     # one left by a hub that stopped mid-suite
        _git(folder, "worktree", "add", "--detach", str(checkout), commit)
        try:
            done = subprocess.run([python_exe(), "-m", "pytest", "-q", "-p", "no:cacheprovider"],
                                  cwd=checkout, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=TIMEOUT_S, env=_env(),
                                  creationflags=NO_WINDOW)
        except subprocess.TimeoutExpired:
            return {"passed": False, "summary": f"stopped after {TIMEOUT_S // 60} minutes", "tail": ""}
        lines = [line for line in (done.stdout + done.stderr).splitlines() if line.strip()]
        summary = _summary(lines) or f"pytest exited with {done.returncode}"
        return {"passed": done.returncode == 0, "summary": summary,
                "tail": "\n".join(lines[-TAIL_LINES:])}
    finally:
        _git(folder, "worktree", "remove", "--force", str(checkout), check=False)
        shutil.rmtree(scratch, ignore_errors=True)


def _summary(lines: list[str]) -> str:
    """pytest -q's last line, e.g. "1720 passed in 312.04s", without the
    "=" padding it gets when something failed."""
    for line in reversed(lines):
        text = line.strip().strip("=").strip()
        if " passed" in text or " failed" in text or " error" in text or "no tests ran" in text:
            return text
    return ""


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
