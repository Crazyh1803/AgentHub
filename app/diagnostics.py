"""Settings > Diagnostics (RV14): how the hub is doing, as text to copy.

The report is meant for a bug report, perhaps a public one, so it holds only
what is listed here: counts, runs by number, and of the log when and where
something happened (safe_lines()), never its messages. Deleting this module means removing
its tab in main.py and settings.html.
"""

import platform
import re
import sqlite3
from pathlib import Path

from app import db, log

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
        f"## From the log's last {LOG_LINES} lines",
        *(safe_lines(log.tail(db_path, LOG_LINES)) or ["nothing"]),
    ]
    return "\n".join(lines)


def _working(found: dict[str, bool]) -> str:
    return ", ".join(f"{name} {'ok' if ok else 'not available'}" for name, ok in sorted(found.items())) or "none"


# What may leave this computer, of the log: when, how bad, where in the hub's
# code, which run, these fixed messages, and an error's kind and its place.
_ENTRY = re.compile(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d [A-Z]+ \w+:\d+(?: \[run \d+\])?) (.*)")
_FIXED = re.compile(r"ended: exit code -?\d+ after \d+ s, \d+ files changed|stopped|the hub's own part of the run failed")
_FRAME = re.compile(r'  File ".*[\\/](app[\\/][\w\\/]+\.py)", line (\d+), in (\w+)')
_ERROR = re.compile(r"((?:\w+\.)*\w*(?:Error|Exception|Interrupt|Warning|Expired))(?::.*)?")


def safe_lines(lines: list[str]) -> list[str]:
    """The log without its messages: they may quote a task, a path or a key."""
    found = []
    for line in lines:
        if entry := _ENTRY.fullmatch(line):
            found.append(f"{entry[1]} {entry[2] if _FIXED.fullmatch(entry[2]) else '(message in the log)'}")
        elif frame := _FRAME.fullmatch(line):
            found.append(f"  {frame[1]}:{frame[2]} in {frame[3]}")
        elif error := _ERROR.fullmatch(line):
            found.append(f"  {error[1]}")
    return found
