"""Settings > Diagnostics (RV14): how the hub is doing, as text to copy.

The report is meant for a bug report, perhaps a public one: runs by number,
never project names, tasks, outputs or addresses; what looks like a secret
and the user's own folder are replaced. Deleting this module means removing
its tab in main.py and settings.html.
"""

import platform
import re
import sqlite3
from pathlib import Path

from app import db, log, reports

FAILED_RUNS = 10
LOG_LINES = 100


def report(conn: sqlite3.Connection, db_path: Path, code: str, agents: dict[str, bool], tools: dict[str, bool],
           last_backup: str) -> str:
    """`agents` and `tools`: name -> is it working now."""
    count = {table: conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
             for table in ("projects", "runs", "assets")}
    going = [row[0] for row in conn.execute("SELECT id FROM runs WHERE finished_at IS NULL ORDER BY id")]
    failed = conn.execute("SELECT id, agent, exit_code, finished_at FROM runs WHERE exit_code <> 0 "
                          "ORDER BY id DESC LIMIT ?", (FAILED_RUNS,)).fetchall()
    size = db_path.stat().st_size / 1_000_000
    lines = [
        "# Agent Hub report",
        f"Code: {code or 'unknown'}",
        f"System: {platform.platform()}, Python {platform.python_version()}, SQLite {sqlite3.sqlite_version}",
        f"Database: {size:.1f} MB, version {db.schema_version(conn)}, {count['projects']} projects, "
        f"{count['runs']} runs, {count['assets']} files",
        f"Last backup: {last_backup or 'none'}",
        f"Agents: {_working(agents)}",
        f"Tools: {_working(tools)}",
        f"Running now: {', '.join(f'run {n}' for n in going) or 'nothing'}",
        "",
        "## Last failed runs",
        *([f"run {r['id']}: {r['agent']}, exit code {r['exit_code']}, {r['finished_at']}" for r in failed] or ["none"]),
        "",
        f"## The log's last {LOG_LINES} lines",
        *(log.tail(db_path, LOG_LINES) or ["empty"]),
    ]
    names = [row[0] for row in conn.execute("SELECT name FROM projects")]
    return hide("\n".join(lines), names)


def _working(found: dict[str, bool]) -> str:
    return ", ".join(f"{name} {'ok' if ok else 'not available'}" for name, ok in sorted(found.items())) or "none"


_HOST = re.compile(r"\b[\w-]+(?:\.[\w-]+)*\.ts\.net\b|\b\d{1,3}(?:\.\d{1,3}){3}\b", re.IGNORECASE)


def hide(text: str, projects: list[str] = ()) -> str:
    """Secrets, project names, the user's own folder and its name, and addresses out of a text."""
    for name in sorted(projects, key=len, reverse=True):
        if len(name) > 2:
            text = re.sub(rf"(?<!\w){re.escape(name)}(?!\w)", "[project]", text, flags=re.IGNORECASE)
    home = Path.home()
    for shown in {str(home), home.as_posix(), str(home).replace("\\", "\\\\")}:
        text = re.sub(re.escape(shown), "~", text, flags=re.IGNORECASE)
    if len(home.name) > 2:
        text = re.sub(rf"\b{re.escape(home.name)}\b", "~", text, flags=re.IGNORECASE)
    return _HOST.sub(reports.HIDDEN, reports.redact(text))
