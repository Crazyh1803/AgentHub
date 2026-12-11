"""Claude's real quota, asked for on demand (Dan 2026-12-11).

`claude -p /usage` is answered by the CLI itself: no model, no tokens, $0.
Its text gives the percent used of the current session (the 5-hour window)
and of the week, and when each resets. This module asks for it, checks the
reply really was that free local command, and saves the numbers to the same
snapshot file the status-line tap writes (app/usage_tap.py), so
`usage.read_claude()` reads them the same way.

When it asks (app/main.py wires it): when the hub starts, when Refresh is
pressed, after a Claude run finishes, and when a plan ends (plan steps don't
announce themselves one by one). Off unless `usage.ask` names the command in
capabilities.yaml. Deleting this file and its lines in main.py leaves the
status-line tap as the only source, as before.
"""

import json
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from app.procs import NO_WINDOW
from app.usage_tap import save

TIMEOUT_S = 45
SOURCE = "claude /usage"
# "/usage" text label -> the status line's slot name (what the snapshot holds)
SLOTS = {"session": "five_hour", "week (all models)": "seven_day"}
LINE = re.compile(r"\s*Current\s+([^:]+?):\s*(\d+(?:\.\d+)?)%\s*used(?:\s*\W+\s*resets\s+(.+?))?\s*$", re.I)
RESET = re.compile(r"(?:([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2}),?\s+)?(\d{1,2})(?::(\d{2}))?\s*([ap]m)\s*\(([^)]+)\)", re.I)

_asking = threading.Lock()      # one ask at a time; a second one meanwhile is skipped


class QuotaError(Exception):
    pass


def settings(capabilities_file: Path) -> tuple[str, Path] | None:
    """(command, snapshot path) for the agent whose usage reader is
    claude_logs with both `ask` and `snapshot` set; None if it's off."""
    try:
        data = yaml.safe_load(capabilities_file.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return None
    for entry in data.values() if isinstance(data, dict) else ():
        usage = entry.get("usage") if isinstance(entry, dict) else None
        if isinstance(usage, dict) and usage.get("reader") == "claude_logs" \
                and usage.get("ask") and usage.get("snapshot"):
            return str(usage["ask"]), Path(str(usage["snapshot"])).expanduser()
    return None


def agents(capabilities_file: Path) -> set[str]:
    """The agents whose runs spend Claude quota (reader claude_logs)."""
    try:
        data = yaml.safe_load(capabilities_file.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return set()
    return {name for name, entry in (data.items() if isinstance(data, dict) else ())
            if isinstance(entry, dict) and isinstance(entry.get("usage"), dict)
            and entry["usage"].get("reader") == "claude_logs"}


def reset_time(text: str, now: datetime) -> datetime | None:
    """'Dec 11, 3:59pm (Europe/Berlin)' or '5pm (Europe/Berlin)' in UTC; None
    if it can't be read. Without the zone's data (Windows has no tzdata) the
    time is read as this computer's own, which is the zone the CLI reports."""
    match = RESET.fullmatch(text.strip())
    if not match:
        return None
    month, day, hour, minute, half, zone = match.groups()
    hour, minute = int(hour), int(minute or 0)
    if not 1 <= hour <= 12 or minute > 59:
        return None
    hour = hour % 12 + (12 if half.lower() == "pm" else 0)
    try:
        from zoneinfo import ZoneInfo
        tz = timezone.utc if zone.strip().upper() in ("UTC", "ETC/UTC") else ZoneInfo(zone.strip())
    except Exception:
        tz = None

    def at(year: int) -> datetime:
        if month:
            naive = datetime(year, datetime.strptime(month.title(), "%b").month, int(day), hour, minute)
        else:
            local = now.astimezone(tz) if tz else now.astimezone()
            naive = datetime(local.year, local.month, local.day, hour, minute)
        return (naive.replace(tzinfo=tz) if tz else naive.astimezone()).astimezone(timezone.utc)

    try:
        moment = at(now.year)
        if month and abs((moment - now).days) > 180:        # around new year
            moment = at(now.year + (1 if moment < now else -1))
        elif not month and moment < now:
            moment += timedelta(days=1)
    except (ValueError, OverflowError, OSError):
        return None
    return moment


def parse(data, now: datetime) -> dict:
    """The snapshot's `rate_limits` from `claude -p /usage --output-format
    json`. Raises QuotaError unless it was the free local command."""
    if not isinstance(data, dict) or data.get("local_command") != "usage" or data.get("num_turns") != 0 \
            or data.get("total_cost_usd") != 0 or not isinstance(data.get("result"), str):
        raise QuotaError("the reply was not Claude Code's own /usage (it may have gone to the model)")
    limits = {}
    for line in data["result"].splitlines():
        match = LINE.match(line)
        slot = SLOTS.get(match.group(1).strip().lower()) if match else None
        if slot is None:
            continue
        reading = {"used_percentage": float(match.group(2))}
        resets = reset_time(match.group(3), now) if match.group(3) else None
        if resets is not None:
            reading["resets_at"] = int(resets.timestamp())
        limits[slot] = reading
    if not limits:
        raise QuotaError("/usage gave no session or week percent")
    return limits


def ask(command: str, snapshot: Path, now: datetime | None = None, run=subprocess.run) -> None:
    """Ask `claude -p /usage` and save the numbers to `snapshot`. Raises
    QuotaError saying why not."""
    exe = shutil.which(command)
    if exe is None:
        raise QuotaError(f"{command} is not on PATH")
    try:
        done = run([exe, "-p", "/usage", "--output-format", "json", "--max-turns", "1", "--tools", ""],
                   capture_output=True, text=True, encoding="utf-8", errors="replace",
                   stdin=subprocess.DEVNULL, timeout=TIMEOUT_S, shell=False, creationflags=NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise QuotaError(f"{command} -p /usage failed: {type(exc).__name__}") from None
    try:
        data = json.loads(done.stdout or "")
    except ValueError:
        raise QuotaError(f"{command} -p /usage printed no JSON (exit code {done.returncode})") from None
    now = now or datetime.now(timezone.utc)
    limits = parse(data, now)
    try:
        save(snapshot, {"saved_at": now.isoformat(timespec="seconds"), "source": SOURCE, "rate_limits": limits})
    except OSError as exc:
        raise QuotaError(f"could not save {snapshot}: {exc}") from None


def refresh(capabilities_file: Path, then: Callable[[], object] | None = None, wait: bool = True) -> str | None:
    """Ask once if it's on, then call `then` (the hub re-reads its gauges).
    Returns the problem, or None. With wait=False a second call while one is
    asking is skipped. Never raises."""
    found = settings(capabilities_file)
    if found is None:
        return None
    if not _asking.acquire(blocking=wait):
        return None
    try:
        ask(*found)
        problem = None
    except QuotaError as exc:
        problem = str(exc)
        print(f"Agent Hub: Claude usage not refreshed: {problem}", file=sys.stderr)
    except Exception as exc:        # never break the caller
        problem = f"{type(exc).__name__}: {exc}"
        print(f"Agent Hub: Claude usage not refreshed: {problem}", file=sys.stderr)
    finally:
        _asking.release()
    if then is not None:
        try:
            then()
        except Exception as exc:
            print(f"Agent Hub: usage re-read failed: {type(exc).__name__}", file=sys.stderr)
    return problem


def in_background(capabilities_file: Path, then: Callable[[], object] | None = None) -> None:
    threading.Thread(target=refresh, args=(capabilities_file, then, False), daemon=True).start()


def listener(capabilities_file: Path, then: Callable[[], object] | None = None):
    """For app/events.py: ask after a Claude run, and when a plan ends."""
    def on_event(event: str, data: dict) -> None:
        if event == "plan_settled":
            in_background(capabilities_file, then)
        elif event == "run_finished":
            run = data.get("run") or {}
            if run.get("agent") in agents(capabilities_file):
                in_background(capabilities_file, then)
    return on_event
