"""The hub's own tests for Hub Maintenance (M4a, .ai/plans/self-maintenance.md).

Button only (Dan, 2026-12-13): the suite runs agent-written tests with
Dan's own permissions, so it never starts by itself. "Run the hub's tests"
on a Hub Maintenance run (main.py) runs `pytest -q` on the branch's commit
at that moment, in a throwaway detached worktree of it, so a task started
meanwhile can't change the files under the tests. One suite at a time; a
commit already tested isn't tested again. Results are kept in the hub's
own data folder (data/hub-tests/<commit>.json), never in the worktree an
agent can write to, and `passed()` tells Merge into the hub (M4b) whether
a commit passed. `stop()` ends a suite when the hub closes.

Deleting this file, its route and button leaves runs as they were.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from datetime import datetime
from pathlib import Path

from app.instance import DESKTOP_ENV
from app.procs import NO_WINDOW, TREE_FLAGS, ProcessTree, tree_options

TIMEOUT_S = 60 * 60     # the whole suite took 19 minutes on the laptop (2026-12-13)
TAIL_LINES = 60
MOST_COMPARED = 30                  # tested() looks at the newest results only
PREFIX = "agenthub-tests-"          # the throwaway checkouts' folders, in the temp folder
_one_at_a_time = threading.Lock()
_reserved = threading.Lock()          # reserve(): from the button's click to the noted result
_running: ProcessTree | None = None   # the suite's pytest, while one runs
_current: dict | None = None          # {"commit", "since"} from reserve() to release(), for the pages
_state = threading.Lock()             # _current and _reserved change together
_stopping = threading.Event()         # the hub is closing: no suite starts, a running one ends


class Stopped(Exception):
    """The hub closed during the suite: no result."""


def python_exe() -> str:
    """The hub's own Python. run.bat starts the hub with pythonw.exe, which
    has no console: the tests use python.exe beside it when it is there."""
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe" and (exe.parent / "python.exe").is_file():
        return str(exe.parent / "python.exe")
    return str(exe)


def head(folder: Path) -> str:
    """The commit `folder` is on. Raises subprocess.CalledProcessError or OSError."""
    return _git(folder, "rev-parse", "HEAD").stdout.strip()


def result_for(results: Path, commit: str) -> dict | None:
    """The recorded result for this commit, or None (also for a malformed one)."""
    if not is_sha(commit):
        return None
    try:
        result = json.loads((results / f"{commit}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return result if _well_formed(result) and result["commit"] == commit else None


def tested(results: Path, folder: Path, commit: str) -> dict | None:
    """The result for `commit`, or a passing result for a tested commit with
    exactly the same files. Bringing in a branch that adds nothing new makes
    a new commit but no new code, and that shouldn't mean another 20 minutes
    of tests. Another commit's failure doesn't count: it may have been a
    one-off, and this commit can still be tested."""
    found = result_for(results, commit)
    if found is not None or not is_sha(commit):
        return found
    files = _files(folder, commit)
    try:
        newest = sorted(results.glob("*.json"), key=lambda path: path.stat().st_mtime, reverse=True)
    except OSError:
        return None
    for path in newest[:MOST_COMPARED]:
        other = result_for(results, path.stem)
        if files and other is not None and other["passed"] is True and _files(folder, other["commit"]) == files:
            return other
    return None


def _files(folder: Path, commit: str) -> str:
    """The id of `commit`'s files (its tree), or "" when it can't be read."""
    try:
        done = _git(folder, "rev-parse", "-q", "--verify", f"{commit}^{{tree}}", check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def passed(results: Path, commit: str) -> bool:
    result = result_for(results, commit)
    return result is not None and result["passed"] is True


def reserve(commit: str = "") -> bool:
    """Hold the hub's tests for a suite about to start (the button), so a
    merge (M4b) sees them busy from the click on. False if already held.
    `commit` is what the pages say is being tested."""
    global _current
    with _state:
        if not _reserved.acquire(blocking=False):
            return False
        _current = {"commit": commit, "since": datetime.now().strftime("%H:%M")}
        return True


def release() -> None:
    global _current
    with _state:
        _current = None
        if _reserved.locked():
            _reserved.release()


def running() -> dict | None:
    """{"commit", "since" (local HH:MM)} while a suite the button started is
    reserved or running, else None. What the run page and merge panel show."""
    current = _current
    return dict(current) if current is not None and busy() else None


def failures(result: dict | None) -> list[str]:
    """The failing tests' ids from a result's tail (pytest's short summary)."""
    names = []
    for line in str((result or {}).get("tail") or "").splitlines():
        for word in ("FAILED ", "ERROR "):
            if line.startswith(word):
                names.append(line[len(word):].split(" - ", 1)[0].strip())
    return list(dict.fromkeys(n for n in names if n))


def busy() -> bool:
    return _reserved.locked() or _one_at_a_time.locked()


def start() -> None:
    """The hub is starting (again, in tests): suites may run."""
    _stopping.clear()


def stop() -> None:
    """The hub is closing: end a running suite and everything it started,
    and start no other. Never raises."""
    _stopping.set()
    tree = _running
    if tree is not None:
        tree.kill()


def run_tests(folder: Path, commit: str, results: Path) -> dict:
    """Test `commit` of `folder`'s repo, record it in `results` and return it:
    {"commit", "passed", "summary", "tail"} plus "earlier": True when that
    commit already had a result (nothing was run again). A failing suite is
    a result; raises Stopped when the hub closed meanwhile, ValueError for
    a commit that isn't a full sha, and subprocess.SubprocessError or
    OSError for git trouble."""
    if not is_sha(commit):
        raise ValueError(f"not a commit: {commit!r}")
    with _one_at_a_time:            # saved before the next one looks for it
        earlier = result_for(results, commit)
        if earlier is not None:
            return {**earlier, "earlier": True}
        if _stopping.is_set():
            raise Stopped()
        result = {"commit": commit, **_suite(folder, commit)}
        results.mkdir(parents=True, exist_ok=True)
        (results / f"{commit}.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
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
        if _stopping.is_set():
            raise Stopped()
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
    global _running
    tree = ProcessTree(proc)
    _running = tree
    try:
        if _stopping.is_set():      # stop() came before the tree was known
            tree.kill()
        try:
            out, _ = proc.communicate(timeout=TIMEOUT_S)
            return out, proc.returncode
        except subprocess.TimeoutExpired:
            tree.kill()
            out, _ = proc.communicate()
            return out, None
    finally:
        _running = None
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
    env.pop(DESKTOP_ENV, None)      # the tests expect a browser hub, whichever way this one runs
    return env


def is_sha(commit) -> bool:
    return isinstance(commit, str) and len(commit) == 40 and all(c in "0123456789abcdef" for c in commit)


def _git(folder: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True,
                          check=check, timeout=120, creationflags=NO_WINDOW)
