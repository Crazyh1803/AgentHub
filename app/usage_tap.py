"""Claude Code status-line tap: saves Claude's real quota for the hub (v0.2).

Claude Code runs the status-line command after each message and pipes it a
JSON blob that includes `rate_limits` (percent used of the 5-hour and weekly
windows, and when each resets). This script saves that part to a snapshot
file, which the hub's `claude_logs` reader picks up (`usage.snapshot` in
capabilities.yaml), and prints a short status line for the CLI.

No model is called and nothing is sent anywhere. Standard library only, so
Claude Code can run it with plain `python`, outside the hub.

In ~/.claude/settings.json:
    "statusLine": {"type": "command",
                   "command": "python <hub folder>/app/usage_tap.py"}
An optional argument is the snapshot path (default ~/.claude/usage_snapshot.json).
"""

import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_SNAPSHOT = "~/.claude/usage_snapshot.json"


def snapshot(data: dict, now: datetime) -> dict:
    """What gets saved. `fields` lists the blob's top-level keys, so a missing
    `rate_limits` (an older CLI, or a renamed field) is easy to spot."""
    return {
        "saved_at": now.isoformat(timespec="seconds"),
        "rate_limits": data.get("rate_limits"),
        "fields": sorted(data),
    }


def status_text(rate_limits) -> str:
    def pct(slot):
        window = rate_limits.get(slot) if isinstance(rate_limits, dict) else None
        value = window.get("used_percentage") if isinstance(window, dict) else None
        return f"{value:.0f}%" if isinstance(value, (int, float)) else "?"
    return f"5h {pct('five_hour')} | 7d {pct('seven_day')}"


def save(path: Path, content: dict) -> None:
    """Write atomically, so the hub never reads a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(content, out, indent=2)
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def main(argv: list[str], stdin=sys.stdin) -> str:
    target = Path(argv[1] if len(argv) > 1 else DEFAULT_SNAPSHOT).expanduser()
    try:
        data = json.load(stdin)
        if not isinstance(data, dict):
            return "usage tap: no data"
        content = snapshot(data, datetime.now(timezone.utc))
        save(target, content)
        return status_text(content["rate_limits"])
    except Exception as error:     # never break the status line
        return f"usage tap: {type(error).__name__}"


if __name__ == "__main__":
    print(main(sys.argv))
