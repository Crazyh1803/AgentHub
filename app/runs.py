"""Tasks and runs: records them, and executes one run wrapped in git commits.

See docs/features/tasks-and-runs.md, and decision 11 in docs/archive/decisions.md.
"""

import dataclasses
import json
import os
import shutil
import sqlite3
import subprocess
import time
import traceback
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from app import events, look, reports, state, stopping, tokens
from app.adapters.base import EXIT_TIMED_OUT, Adapter, RunResult, make_result
from app.db import NEXT_RUN_ID, connect, save_texts
from app.heavy_lock import run_with_lock
from app.log import about_run, log
from app.packer import fenced
from app.settings import ROOT
from app.procs import NO_WINDOW, is_running

EXIT_HUB_ERROR = 125    # the hub itself failed (git, files), not the agent
CUT_OFF = "Hub error: the hub stopped while this run was in progress."
QUESTIONS = "questions"     # a task's status when its run asked before starting (R3)
DIFF_LIMIT = 1_000_000      # characters of a run's diff that are kept
DIFF_ATTRIBUTES = ROOT / "config" / "gitattributes"    # file types whose text never goes in a diff


class RunError(Exception):
    """The hub could not do its part of a run."""


def create_task(
    conn: sqlite3.Connection,
    project_id: int,
    title: str,
    description: str,
    task_type: str,
    agent: str,
    follows_run_id: int | None = None,
) -> int:
    cursor = conn.execute(
        "INSERT INTO tasks (project_id, title, description, type, agent, follows_run_id, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (project_id, title.strip(), description.strip(), task_type, agent, follows_run_id, _now()),
    )
    conn.commit()
    return cursor.lastrowid


def start_run(conn: sqlite3.Connection, task_id: int, agent: str, model: str | None = None,
              may_ask: bool = False, answers: int | None = None) -> int:
    """Insert the run row (so its id exists) and mark the task as running.
    `may_ask`: its brief lets it ask questions first (R3); `answers`: the run
    whose questions it answers."""
    cursor = conn.execute(
        "INSERT INTO runs (id, task_id, agent, model, started_at, may_ask, answers) "
        f"VALUES ({NEXT_RUN_ID}, ?, ?, ?, ?, ?, ?)",
        (task_id, agent, model, _now(), int(may_ask), answers),
    )
    conn.execute("UPDATE tasks SET status = 'running' WHERE id = ?", (task_id,))
    conn.commit()
    events.emit("run_started", run_id=cursor.lastrowid)
    return cursor.lastrowid


_ABOUT_RUN = """
       tasks.title, tasks.type AS task_type,
       tasks.agent AS asked_agent, tasks.project_id, tasks.follows_run_id, tasks.status AS task_status,
       projects.name AS project_name, projects.path AS project_path, projects.uid AS project_uid
FROM runs
JOIN tasks ON tasks.id = runs.task_id
JOIN projects ON projects.id = tasks.project_id
"""
# Everything of a run, with its long texts (db.run_texts, RV13).
RUN_QUERY = f"""
SELECT runs.*, unpack(run_texts.stdout) AS stdout, unpack(run_texts.stderr) AS stderr,
       unpack(run_texts.diff) AS diff, tasks.description, {_ABOUT_RUN}
LEFT JOIN run_texts ON run_texts.run_id = runs.id
"""
# What the run lists show (RV11): not the long texts or the task's own.
LIST_QUERY = f"""
SELECT runs.id, runs.agent, runs.model, runs.started_at, runs.finished_at, runs.duration_s, runs.exit_code,
       runs.command, runs.files_changed, runs.tokens_in, runs.tokens_out, runs.tokens_cached,
       runs.accepted, runs.accept_reason, {_ABOUT_RUN}
"""


_NO_DIFF = RUN_QUERY.replace("unpack(run_texts.diff) AS diff", "NULL AS diff")


def get_run(conn: sqlite3.Connection, run_id: int, diff: bool = True) -> sqlite3.Row | None:
    """One run whole; `diff=False` leaves that out (None), by far the longest text."""
    return conn.execute((RUN_QUERY if diff else _NO_DIFF) + "WHERE runs.id = ?", (run_id,)).fetchone()


def recent_runs(conn: sqlite3.Connection, limit: int = 10) -> list[sqlite3.Row]:
    """The latest runs across every project, newest first, as LIST_QUERY has them."""
    return conn.execute(LIST_QUERY + "ORDER BY runs.id DESC LIMIT ?", (limit,)).fetchall()


def list_runs(conn: sqlite3.Connection, project_id: int, limit: int = -1,
              before: int | None = None) -> list[sqlite3.Row]:
    """The project's runs, newest first, as LIST_QUERY has them; `before`:
    only those older than that run."""
    return conn.execute(
        LIST_QUERY + "WHERE tasks.project_id = ? AND runs.id < ? ORDER BY runs.id DESC LIMIT ?",
        (project_id, 2**63 - 1 if before is None else before, limit)
    ).fetchall()


def count_runs(conn: sqlite3.Connection, project_id: int) -> int:
    return conn.execute("SELECT count(*) FROM runs JOIN tasks ON tasks.id = runs.task_id "
                        "WHERE tasks.project_id = ?", (project_id,)).fetchone()[0]


def whole_runs(conn: sqlite3.Connection, project_id: int) -> list[sqlite3.Row]:
    """list_runs() with everything: for the Ideas page, which shows the replies."""
    return conn.execute(RUN_QUERY + "WHERE tasks.project_id = ? ORDER BY runs.id DESC", (project_id,)).fetchall()


def retried_as(conn: sqlite3.Connection, run) -> sqlite3.Row | None:
    """The first later run in the same project of a task with the same title
    and description: this run was already sent again (a retry, or a plan
    step re-routed after a usage limit). None if not."""
    return conn.execute(
        "SELECT runs.id, runs.agent FROM runs JOIN tasks ON tasks.id = runs.task_id "
        "WHERE tasks.project_id = ? AND tasks.title = ? AND tasks.description = ? "
        "AND runs.id > ? AND runs.agent != 'note' ORDER BY runs.id LIMIT 1",   # a captured idea (W2) is no retry
        (run["project_id"], run["title"], run["description"], run["id"]),
    ).fetchone()


def followed_by(conn: sqlite3.Connection, run_id: int) -> list[sqlite3.Row]:
    """The runs whose task follows up on this run (a follow-up, or the next
    pipeline step), oldest first."""
    return conn.execute(
        "SELECT runs.id, tasks.title FROM runs JOIN tasks ON tasks.id = runs.task_id "
        "WHERE tasks.follows_run_id = ? ORDER BY runs.id",
        (run_id,),
    ).fetchall()


def thread_for(conn: sqlite3.Connection, run_id: int, limit: int = 3) -> list[dict]:
    """The run and the runs it follows up on, oldest first, at most `limit`.

    Each is a plain dict for the packer: run_id, title, description, agent,
    model, exit_code, files_changed (list) and report (the agent's output).
    """
    thread = []
    seen = set()
    next_id = run_id
    while next_id is not None and next_id not in seen and len(thread) < limit:
        seen.add(next_id)
        run = get_run(conn, next_id)
        if run is None:
            break
        thread.append({
            "run_id": run["id"],
            "title": run["title"],
            "description": run["description"],
            "agent": run["agent"],
            "model": run["model"],
            "exit_code": run["exit_code"],
            "files_changed": json.loads(run["files_changed"] or "[]"),
            "report": run["stdout"] or "",
        })
        next_id = run["follows_run_id"]
    return list(reversed(thread))


def project_is_busy(conn: sqlite3.Connection, project_id: int) -> bool:
    """True while a run is in progress; two runs would fight over the git tree."""
    return run_in_progress(conn, project_id) is not None


def run_in_progress(conn: sqlite3.Connection, project_id: int) -> int | None:
    """The id of the project's run that is going now."""
    row = conn.execute(
        "SELECT runs.id FROM runs JOIN tasks ON tasks.id = runs.task_id "
        "WHERE tasks.project_id = ? AND runs.finished_at IS NULL LIMIT 1",
        (project_id,),
    ).fetchone()
    return row["id"] if row else None


def any_run_in_progress(conn: sqlite3.Connection) -> bool:
    return conn.execute("SELECT 1 FROM runs WHERE finished_at IS NULL LIMIT 1").fetchone() is not None


def answering_run(conn: sqlite3.Connection, run_id: int) -> int | None:
    """The run that answers this run's questions (R3), running or finished;
    not one fail_run() ended before it began."""
    row = conn.execute(
        "SELECT id FROM runs WHERE answers = ? AND NOT (exit_code IS ? AND duration_s IS NULL) "
        "ORDER BY id LIMIT 1", (run_id, EXIT_HUB_ERROR)).fetchone()
    return row["id"] if row else None


def was_cut_off(run) -> bool:
    """RV17: the hub stopped while this run was going (fail_unfinished_runs).
    Nothing starts it again by itself: its page offers Run again."""
    return run["exit_code"] == EXIT_HUB_ERROR and (run["stderr"] or "").startswith(CUT_OFF)


def fail_run(conn: sqlite3.Connection, run_id: int, reason: str) -> None:
    """End a run that never started (its job could not be scheduled), so the
    project is not left busy."""
    conn.execute("UPDATE runs SET finished_at = ?, exit_code = ? WHERE id = ?", (_now(), EXIT_HUB_ERROR, run_id))
    save_texts(conn, run_id, stderr=f"Hub error: {reason}")
    conn.execute("UPDATE tasks SET status = 'failed' WHERE id = (SELECT task_id FROM runs WHERE id = ?)",
                 (run_id,))
    conn.commit()
    _announce(conn, run_id, None)


def add_note(conn: sqlite3.Connection, run_id: int, note: str) -> None:
    """Add a line to a finished run's stderr, shown on its page."""
    conn.execute("INSERT OR IGNORE INTO run_texts (run_id) VALUES (?)", (run_id,))
    conn.execute("UPDATE run_texts SET stderr = pack(trim(coalesce(unpack(stderr), '') || char(10) || ?, char(10) || ' ')) "
                 "WHERE run_id = ?", (note, run_id))        # one statement: two notes at once both stay
    conn.commit()


def judge(conn: sqlite3.Connection, run_id: int, accepted: bool | None, reason: str = "",
          seen: bool | None = None) -> None:
    """RV8: keep what Dan says of a result; None takes it back. A record
    only: it undoes and starts nothing. `seen`: what his page showed; if
    another tab changed it since, nothing changes."""
    reason = " ".join(reason.split())[:REASON_LIMIT] if accepted is not None else ""
    conn.execute("UPDATE runs SET accepted = ?, accept_reason = ? WHERE id = ? AND accepted IS ?",
                 (accepted, reason or None, run_id, seen))
    conn.commit()


def fail_unfinished_runs(conn: sqlite3.Connection) -> int:
    """At startup: a run with no end time was cut off when the hub stopped."""
    cut_off = [row[0] for row in conn.execute("SELECT id FROM runs WHERE finished_at IS NULL")]
    for run_id in cut_off:
        conn.execute("UPDATE runs SET finished_at = ?, exit_code = ? WHERE id = ?", (_now(), EXIT_HUB_ERROR, run_id))
        save_texts(conn, run_id, stderr=CUT_OFF)
    conn.execute("UPDATE tasks SET status = 'failed' WHERE status = 'running'")
    conn.commit()
    return len(cut_off)


def execute_run(
    db_path: Path, run_id: int, adapter: Adapter, brief: str, folder: Path, route_note: str = "",
    announce: bool = True,
) -> None:
    """Do one run from start to finish. Meant for a background thread.

    `adapter` is an agent adapter or a hub tool (app/tools/): both have
    run(text, workdir). For a tool, `brief` is the task's parameters.

    Brief file, snapshot commit, agent, diff, runs/<id>.md, run commit, then
    the result is saved. Never raises: a hub failure is recorded on the run.
    Then a `run_finished` event (app/events.py), unless `announce` is False
    (a plan's steps: the plan announces itself when it settles).
    """
    with closing(connect(db_path)) as conn, about_run(run_id):
        run = get_run(conn, run_id)
        log.info(f"started: {run['agent']}")
        brief_path = f"runs/{run_id}-brief.md"
        result = None
        try:
            git = shutil.which("git")
            if git is None:
                raise RunError("git was not found on PATH")
            (folder / "runs").mkdir(exist_ok=True)
            (folder / brief_path).write_text(brief, encoding="utf-8")
            look.hold(folder)       # AC2: before the snapshot, so that never keeps a spoiled look
            try:
                _stage(git, folder)
                _commit(git, folder, f"hub: snapshot before run {run_id}")
                base = _git(git, folder, "rev-parse", "HEAD").strip()
                result = _do(run_id, adapter, brief, folder)
            finally:
                put_back = look.release(folder)
            if put_back:        # AC2: only Dan changes it
                route_note = f"{route_note}; {LOOK_PUT_BACK}".lstrip("; ")
            if result.exit_code in (EXIT_TIMED_OUT, stopping.EXIT_STOPPED):
                _free_index(git, folder, result.started_at.timestamp())

            _stage(git, folder)
            # Generated machine files (STL, G-code...) show as one line, not their text.
            result.diff = _git(git, folder, "-c", f"core.attributesFile={DIFF_ATTRIBUTES.as_posix()}",
                               "diff", "--cached", base)
            names = _git(git, folder, "-c", "core.quotepath=false", "diff", "--cached", "--name-only", base)
            result.files_changed = [name for name in names.splitlines() if not look.inside(name)]    # Dan's, not its
            _check_asked(run, result)       # before the report and STATE.md record it
            cut = _cut_diff(result.diff, run_id)
            report = run_markdown(run, dataclasses.replace(result, diff=cut), brief_path, route_note)
            (folder / "runs" / f"{run_id}.md").write_text(report, encoding="utf-8")
            _update_state(conn, run, result, folder)
            _stage(git, folder)
            _commit(git, folder, f"hub: run {run_id} - {run['title']}")
            result.diff = cut       # only now has git all of it
        except Exception as exc:        # never leave a run unfinished: the hub failed
            if result is None:
                now = datetime.now(timezone.utc)
                result = RunResult(
                    agent=run["agent"], started_at=now, finished_at=now, duration_s=0,
                    exit_code=EXIT_HUB_ERROR, stdout="", stderr="",
                )
            # Not RunError or OSError: a bug in the hub (a tool raising, say). Its
            # traceback goes on the run, for Report to Hub Maintenance (M5).
            log.exception("the hub's own part of the run failed")
            detail = str(exc) if isinstance(exc, (RunError, OSError, look.LookError)) else traceback.format_exc().strip()
            own = (f" (the run itself exited {result.exit_code})"
                   if result.exit_code not in (0, None, EXIT_HUB_ERROR) else "")
            result.stderr = f"{result.stderr}\nHub error{own}: {detail}".strip()
            # Always the hub's exit code, so the failure reads as the hub's (M5), never the project's.
            result.exit_code = EXIT_HUB_ERROR
            _reconcile(conn, run, result, folder, brief_path, route_note)
        _save_result(conn, run, result, brief_path)
        log.info(f"ended: exit code {result.exit_code} after {result.duration_s:.0f} s, "
                 f"{len(result.files_changed)} files changed")
        if stopping.asked(run_id) and result.exit_code != stopping.EXIT_STOPPED:
            add_note(conn, run_id, "Stop came when it had already finished; nothing that follows it starts.")
        if announce:
            _announce(conn, run_id, folder)


def _do(run_id: int, adapter: Adapter, brief: str, folder: Path) -> RunResult:
    """The run itself, which the run page can stop (app/stopping.py). What a
    stopped run changed is committed like any other run's."""
    with stopping.doing(run_id):
        if stopping.asked():
            return make_result(adapter.name, datetime.now(timezone.utc), stopping.EXIT_STOPPED, "",
                               "Stopped before it started.")
        result = run_with_lock(adapter, brief, folder)
        if stopping.asked() and result.exit_code != stopping.EXIT_STOPPED:
            # A tool may give its program's end a code of its own; or it had
            # just finished: still stopped, so nothing that follows it starts.
            if result.exit_code == 0:
                result.stderr = f"{result.stderr}\nIt finished just as you pressed Stop.".strip()
            result.exit_code = stopping.EXIT_STOPPED
        return result


INDEX_LOCK_WAIT_S = 10
LOOK_PUT_BACK = "it changed the approved look, so the hub put that back"
REASON_LIMIT = 500          # characters of why a result was accepted or rejected


def _free_index(git: str, folder: Path, since: float) -> None:
    """A program ended in the middle of a git command leaves index.lock, and
    the hub could not commit what it changed. Remove one made during the run,
    but only while no git runs on this PC: then nobody holds it, and none can
    take its place. Otherwise it stays, and the commit says it is blocked."""
    lock = folder / _git(git, folder, "rev-parse", "--git-path", "index.lock").strip()
    deadline = time.monotonic() + INDEX_LOCK_WAIT_S
    try:
        while (found := lock.stat()).st_mtime >= since - 1:
            if not is_running("git") and os.path.samestat(found, lock.stat()):
                lock.unlink()
                return
            if time.monotonic() >= deadline:
                return
            time.sleep(0.2)
    except OSError:         # gone, or still open in a program: then the commit says so
        pass


def _reconcile(conn: sqlite3.Connection, run: sqlite3.Row, result: RunResult, folder: Path,
               brief_path: str, route_note: str) -> None:
    """After a hub failure late in the run (the final stage or commit): the
    run's report and STATE.md were already written with the run's own exit
    code; write them again with the hub error, where that still works."""
    report = folder / "runs" / f"{run['id']}.md"
    if not report.exists():
        return
    try:
        report.write_text(run_markdown(run, result, brief_path, route_note), encoding="utf-8")
        _update_state(conn, run, result, folder)
    except Exception:       # noqa: BLE001 (the database still has the truth)
        pass


def _announce(conn: sqlite3.Connection, run_id: int, folder: Path | None) -> None:
    run = get_run(conn, run_id)
    if run is not None:
        events.emit("run_finished", run=dict(run), folder=folder)


def run_markdown(run: sqlite3.Row, result: RunResult, brief_path: str, route_note: str = "") -> str:
    """The text of runs/<id>.md."""
    agent = f"{result.agent} ({route_note})" if route_note else result.agent
    if result.command:      # a tool run: no agent, no model
        commands = "".join(f"\n  - `{line}`" for line in result.command.splitlines())
        who = [f"- Tool: {agent}", f"- Commands:{commands}"]
    else:
        who = [f"- Agent: {agent}", f"- Model: {run['model'] or 'the CLI default'}"]
    lines = [
        f"# Run {run['id']}: {run['title']}",
        "",
        who[0],
        *([f"- Follows: run {run['follows_run_id']}"] if run["follows_run_id"] else []),
        who[1],
        f"- Started: {run['started_at']}",
        f"- Duration: {result.duration_s} s",
        f"- Exit code: {result.exit_code}",
        *([] if result.command else ["- Tokens: " + tokens.describe(
            result.agent, result.exit_code, result.tokens_in, result.tokens_out, result.tokens_cached)]),
        f"- {'Parameters' if result.command else 'Brief sent'}: `{brief_path}`",
        f"- Files changed: {', '.join(result.files_changed) or 'none'}",
        "",
        "## Output",
        fenced(result.stdout),
    ]
    if result.stderr.strip():
        lines += ["", "## Errors and log (stderr)", fenced(result.stderr)]
    if result.diff.strip():
        lines += ["", "## Diff", fenced(result.diff)]
    return "\n".join(lines) + "\n"


def _update_state(conn: sqlite3.Connection, run: sqlite3.Row, result: RunResult, folder: Path) -> None:
    """Rewrite STATE.md's Recent runs with this run first (app/state.py).
    After the diff is taken, so it never counts as a file the run changed."""
    this = {"id": run["id"], "title": run["title"], "agent": run["agent"],
            "exit_code": result.exit_code, "files_changed": result.files_changed}
    earlier = [r for r in list_runs(conn, run["project_id"])
               if r["id"] != run["id"] and r["exit_code"] is not None]
    state.write_recent(folder, [this, *earlier])


def _cut_diff(diff: str, run_id: int) -> str:
    """RV13: a huge diff (generated files, say) is kept up to DIFF_LIMIT
    characters and says so. Git still has the whole change."""
    if len(diff) <= DIFF_LIMIT:
        return diff
    kept = diff[:diff.rfind("\n", 0, DIFF_LIMIT) + 1] or diff[:DIFF_LIMIT]
    return (f"{kept}\n[Agent Hub cut this diff here: {len(kept):,} of its {len(diff):,} characters are shown. "
            f"The project's git history has all of it, in the commit \"hub: run {run_id} - ...\".]\n")


def _asked(run: sqlite3.Row, result: RunResult) -> bool:
    """It was let ask (R3/R4), ended well, and its output is a questions block."""
    return bool(result.exit_code == 0 and run["may_ask"] and reports.parse_questions(result.stdout))


def _check_asked(run: sqlite3.Row, result: RunResult) -> None:
    """Asking means changing nothing: a run that asked and changed files fails."""
    if _asked(run, result) and result.files_changed:
        result.exit_code = 1
        result.stderr = (f"{result.stderr}\nHub: it asked questions but also changed files; "
                         "check the diff, then send it again.").strip()


def _save_result(conn: sqlite3.Connection, run: sqlite3.Row, result: RunResult, brief_path: str) -> None:
    asked = _asked(run, result)
    conn.execute(
        """
        UPDATE runs SET finished_at = ?, duration_s = ?, exit_code = ?,
                        brief_path = ?, files_changed = ?, tokens_in = ?, tokens_out = ?,
                        tokens_cached = ?, command = ?
        WHERE id = ?
        """,
        (
            _now(), result.duration_s, result.exit_code,
            brief_path, json.dumps(result.files_changed),
            result.tokens_in, result.tokens_out, result.tokens_cached, result.command or None, run["id"],
        ),
    )
    save_texts(conn, run["id"], stdout=result.stdout, stderr=result.stderr, diff=result.diff)
    status = "done" if result.exit_code == 0 else "failed"
    if status == "done" and asked:
        status = QUESTIONS      # R3: it asked instead of working
    conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (status, run["task_id"]))
    conn.commit()


NEVER_COMMIT_KEY = "agenthub.neverCommit"     # git config: pathspecs a run never commits
BRANCH_KEY = "agenthub.branch"                # git config: the only branch a run may commit to


def _stage(git: str, folder: Path) -> None:
    """Stage everything, then unstage the paths this checkout's git config
    says never to commit (Hub Maintenance's records, app/hub_project.py),
    whatever its ignore files say. Nothing set: just `add -A`."""
    _git(git, folder, "add", "-A")
    paths = _config(git, folder, NEVER_COMMIT_KEY).split()
    if paths:
        _git(git, folder, "reset", "-q", "--", *paths)


def _commit(git: str, folder: Path, message: str) -> None:
    """Commit what is staged, if anything. Something always is in an ordinary
    project (the brief, the report); in Hub Maintenance those are ignored
    (app/hub_project.py), so a run that changed no code has nothing."""
    _check_branch(git, folder)
    staged = subprocess.run([git, "diff", "--cached", "--quiet"], cwd=folder, creationflags=NO_WINDOW)
    if staged.returncode == 0:
        return
    _git(git, folder, "commit", "-m", message)


def commit_paths(folder: Path, paths: list[Path], message: str) -> None:
    """Commit files or folders the hub wrote after a run (a trend brief, SP2;
    new or rewritten scripts, SP3), and nothing else that may be staged.
    Raises RunError if git fails."""
    git = shutil.which("git")
    if git is None:
        raise RunError("git was not found on PATH")
    _check_branch(git, folder)
    rels = [path.relative_to(folder).as_posix() for path in paths]
    if not rels:
        return
    _git(git, folder, "add", "-A", "--", *rels)
    if subprocess.run([git, "diff", "--cached", "--quiet", "--", *rels], cwd=folder,
                      creationflags=NO_WINDOW).returncode == 0:
        return                                  # nothing changed in those paths
    _git(git, folder, "commit", "-q", "-m", message, "--only", "--", *rels)


def _check_branch(git: str, folder: Path) -> None:
    """A checkout whose git config names its branch (Hub Maintenance:
    hub/maintenance) is never committed to on another one, say after an
    agent switched branches during the run."""
    wanted = _config(git, folder, BRANCH_KEY)
    if not wanted:
        return
    current = _git(git, folder, "branch", "--show-current").strip()
    if current != wanted:
        raise RunError(f"this folder must stay on {wanted}, but it is on {current or 'no branch'}: "
                       "nothing was committed. Switch it back first.")


def _config(git: str, folder: Path, key: str) -> str:
    result = subprocess.run([git, "config", "--get", key], cwd=folder, capture_output=True,
                            text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    return result.stdout.strip() if result.returncode == 0 else ""


def _git(git: str, folder: Path, *args: str) -> str:
    result = subprocess.run(
        [git, *args], cwd=folder, capture_output=True, text=True,
        encoding="utf-8", errors="replace", shell=False, creationflags=NO_WINDOW
    )
    if result.returncode != 0:
        command = next(arg for arg in args if not arg.startswith("-") and "=" not in arg)
        raise RunError(f"git {command} failed in {folder}: {result.stderr.strip()}")
    return result.stdout


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
