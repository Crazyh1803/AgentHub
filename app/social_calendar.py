"""The weekly timeline (social pipeline SP4, Dan 2026-12-17).

Each social project may have a `calendar.yaml` (its own file, so the hub
never rewrites project.yaml), edited on the Content board:

    on: true                     # off until Dan turns it on: the runs use tokens
    day: mon                     # when the week's runs start, in the laptop's local time
    time: "07:00"
    count: 3                     # scripts per week (1-10)
    formats: [dan_video, carousel]
    slots: [tue 18:00, thu 18:00, sat 11:00]   # planned posting times (SP6 uses them)

Once the week's moment has passed, the hub starts the trend brief, and when
that saves a brief, the script run. The week it started is kept in the
hub's `data/social_calendar.json` (not in the project, so no commit churn):
a week runs at most once. If the laptop was off at the moment, it runs on
the next start in the same week (catch-up); a whole week missed is skipped,
never made up twice.

`due()` is pure and takes the clock as an argument, so tests use a fake one.
"""

import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import yaml

from app import social_content

FILE = "calendar.yaml"
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
TIME = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")
WEEK = re.compile(r"\d{4}-W\d{2}")
SLOT = re.compile(r"(mon|tue|wed|thu|fri|sat|sun) ([01]\d|2[0-3]):([0-5]\d)")
MAX_SLOTS = 14


@dataclass
class Calendar:
    on: bool = False
    day: str = "mon"
    time: str = "07:00"
    count: int = 3
    formats: list[str] = field(default_factory=lambda: list(social_content.FORMATS))
    slots: list[str] = field(default_factory=lambda: ["tue 18:00", "thu 18:00", "sat 11:00"])
    problems: list[str] = field(default_factory=list)


class CalendarError(ValueError):
    """A calendar Dan typed that can't be used; the message says why."""


def load(project_folder: Path) -> Calendar:
    """The project's calendar; defaults (off) if there is none. A file that
    can't be used is off, with its problems, so the timer never runs on a guess."""
    path = project_folder / FILE
    if not path.exists():
        return Calendar()
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        return check(data if data is not None else {})
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return Calendar(on=False, problems=[f"{FILE}: {exc}"])


def check(data) -> Calendar:
    """A Calendar from a mapping. Raises CalendarError naming the first problem."""
    if not isinstance(data, dict):
        raise CalendarError("must be a mapping (name: value lines)")
    defaults = Calendar()
    on = data["on"] if "on" in data else data.get(True, False)    # YAML 1.1 reads a bare `on:` key as True
    if not isinstance(on, bool):
        raise CalendarError("on: true or false")
    day = str(data.get("day") or defaults.day).strip().lower()[:3]
    if day not in DAYS:
        raise CalendarError(f"day: one of {', '.join(DAYS)}")
    time = str(data.get("time") or defaults.time).strip()
    if not TIME.fullmatch(time):
        raise CalendarError("time: HH:MM, 24-hour, e.g. 07:00")
    count = data.get("count", defaults.count)
    if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 10:
        raise CalendarError("count: a whole number from 1 to 10")
    formats = data.get("formats", defaults.formats)
    if (not isinstance(formats, list) or not formats
            or any(f not in social_content.FORMATS for f in formats)):
        raise CalendarError(f"formats: one or more of {', '.join(social_content.FORMATS)}")
    slots = data.get("slots", defaults.slots)
    if not isinstance(slots, list) or len(slots) > MAX_SLOTS:
        raise CalendarError(f"slots: a list of up to {MAX_SLOTS}, e.g. [tue 18:00, sat 11:00]")
    slots = [" ".join(str(s).lower().split()) for s in slots]
    bad = next((s for s in slots if not SLOT.fullmatch(s)), None)
    if bad is not None:
        raise CalendarError(f"slot {bad!r}: a day and a time, e.g. tue 18:00")
    return Calendar(on, day, time, count, list(dict.fromkeys(formats)), sorted(set(slots), key=_slot_order))


def _slot_order(slot: str) -> tuple[int, str]:
    day, _, time = slot.partition(" ")
    return DAYS.index(day), time


def parse_slots(text: str) -> list[str]:
    """Slots as typed on the board: separated by commas or new lines."""
    return [part.strip() for part in re.split(r"[,\n]", text) if part.strip()]


def save(project_folder: Path, calendar: Calendar) -> None:
    data = asdict(calendar)
    data.pop("problems")
    text = ("# The weekly timeline (social pipeline SP4): edited on the Content board.\n"
            + yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
    _replace(project_folder / FILE, text)


def _replace(path: Path, text: str) -> None:
    """Write through a new temporary file beside it, then replace (never
    through an existing file or link at a predictable name)."""
    handle, tmp = tempfile.mkstemp(prefix=f".{path.name}-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as out:
            out.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def week(moment: datetime) -> str:
    year, number, _ = moment.isocalendar()
    return f"{year}-W{number:02d}"


def this_weeks_moment(calendar: Calendar, now: datetime) -> datetime:
    """The calendar's day and time in now's ISO week."""
    monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    hour, minute = (int(part) for part in calendar.time.split(":"))
    return monday + timedelta(days=DAYS.index(calendar.day), hours=hour, minutes=minute)


def due(calendar: Calendar, now: datetime, last_week: str) -> bool:
    """Start this week's runs now? On, no problems, the moment has passed this
    week, and this week hasn't started yet."""
    return (calendar.on and not calendar.problems and now >= this_weeks_moment(calendar, now)
            and last_week != week(now))


def next_moment(calendar: Calendar, now: datetime, last_week: str) -> datetime | None:
    """When the timer will start runs next (None when it is off)."""
    if not calendar.on or calendar.problems:
        return None
    moment = this_weeks_moment(calendar, now)
    if last_week == week(now):
        return moment + timedelta(days=7)
    return max(moment, now)


# --- The hub's record of which week each project last started ----------------------

class StateError(OSError):
    """The record of started weeks exists but can't be read: the timer holds
    every start until it can, so no week runs twice."""


def read_state(path: Path) -> dict[str, str]:
    """project uid -> last week started. Only a missing file is an empty record."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise StateError(f"{path.name} can't be read ({exc}); fix or delete it") from exc
    if not isinstance(data, dict):
        raise StateError(f"{path.name} must be a JSON object; fix or delete it")
    bad = next((k for k, v in data.items() if not (isinstance(v, str) and (v == "" or WEEK.fullmatch(v)))), None)
    if bad is not None:
        raise StateError(f"{path.name}: {bad} is not a week like 2026-W52; fix or delete it")
    return {str(k): v for k, v in data.items()}


def mark_started(path: Path, project_uid: str, week_name: str) -> None:
    """Record the week a project started ("" puts back "never")."""
    state = read_state(path)
    if week_name:
        state[project_uid] = week_name
    else:
        state.pop(project_uid, None)
    path.parent.mkdir(parents=True, exist_ok=True)
    _replace(path, json.dumps(state, indent=2, sort_keys=True) + "\n")
