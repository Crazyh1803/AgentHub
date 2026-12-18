"""Posting times and the month's count (social pipeline SP6, Dan 2026-12-17). Pure:
the clock is an argument.

- The timeline's `slots` (`tue 18:00`, calendar.yaml, SP4) are the laptop's
  local time. `upcoming()` turns them into dated times over the next weeks;
  `free()` leaves out times another post already has.
- `set_time()` writes a post's `time` into `post.yaml` with its UTC offset
  (M2 needs it) and the card's `slot`. The content approval (SP5) leaves
  `time` out, so changing it keeps the approval.
- `best_times()` reads the newest trend brief's `## Best times` section
  (SP2 asks for it, in the laptop's local time) as slots to suggest.
- `month()` counts this month's posts against Metricool Free's limit: posts
  already in Metricool (each one counts, whatever its networks) and posts
  with a time this month that aren't there yet.
"""

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

from app import publish_record, social_calendar, social_content, social_post, social_schedule
from app.settings import ROOT

CONFIG_FILE = ROOT / "config" / "metricool.yaml"

LEAD = timedelta(minutes=30)        # a time sooner than this is too late to schedule
WEEKS = 4                           # how far ahead the slots are offered
BEST = re.compile(r"^#{2,3}\s*best (posting )?times?\b", re.I)


def local(when: datetime) -> datetime:
    """A naive local time as an aware one, with the laptop's offset for that date."""
    return when.astimezone() if when.tzinfo is None else when


def exists(naive: datetime) -> bool:
    """False for a local time the clock skips (spring forward): going to UTC
    and back doesn't give the same wall time."""
    aware = naive.astimezone()
    return aware.astimezone(timezone.utc).astimezone().replace(tzinfo=None) == naive.replace(tzinfo=None)


def upcoming(slots: list[str], now: datetime, weeks: int = WEEKS) -> list[datetime]:
    """Each slot's dates from now on, soonest first, at least LEAD away."""
    now = local(now)
    monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    found = set()
    for slot in slots:
        match = social_calendar.SLOT.fullmatch(slot.strip().lower())
        if not match:
            continue
        day, hour, minute = social_calendar.DAYS.index(match.group(1)), int(match.group(2)), int(match.group(3))
        for week in range(weeks + 1):
            naive = (monday + timedelta(days=7 * week + day)).replace(hour=hour, minute=minute, tzinfo=None)
            if not exists(naive):               # skipped by a clock change that night
                continue
            when = local(naive)
            if when >= now + LEAD:
                found.add(when)
    return sorted(found)


def taken(project_folder: Path, but: str = "") -> set[datetime]:
    """Times other posts already have (dropped cards don't hold one)."""
    found = set()
    for package in social_post.find(project_folder):
        if package.name == but or _dropped(package.folder):
            continue
        when = social_post.publish_time(package)
        if when is not None:
            found.add(when)
    return found


def free(slots: list[str], now: datetime, busy: set[datetime], limit: int = 6) -> list[datetime]:
    return [when for when in upcoming(slots, now) if when not in busy][:limit]


def _dropped(folder: Path) -> bool:
    return (folder / social_content.FILE).is_file() and social_content.load(folder).stage == social_content.DROPPED


class SlotError(ValueError):
    """The time can't be used."""


def parse(value: str, now: datetime) -> datetime:
    """A time from the board's form: ISO with an offset (a slot) or a local
    `YYYY-MM-DDTHH:MM` (typed). Raises SlotError."""
    try:
        typed = datetime.fromisoformat(value.strip())
    except ValueError as exc:
        raise SlotError(f"{value!r} is not a date and time") from exc
    if typed.tzinfo is None and not exists(typed):
        raise SlotError(f"{typed:%a %d %b %H:%M} doesn't happen here: the clocks skip it")
    when = local(typed)
    if when < local(now) + LEAD:
        raise SlotError(f"{when:%a %d %b %H:%M} is too soon: at least {int(LEAD.total_seconds() // 60)} minutes ahead")
    return when.replace(second=0, microsecond=0)


def apply(card: social_content.Card, when: datetime) -> None:
    """set_time() and save the card; if the card can't be saved, post.yaml is
    put back, so the two never disagree."""
    path = card.folder / social_post.FILE
    before = path.read_text(encoding="utf-8") if path.is_file() and not path.is_symlink() else None
    card = set_time(card, when)
    try:
        social_content.save(card)
    except BaseException:
        if before is not None:
            social_content.write_file(card.folder, social_post.FILE, before)
        raise


def set_time(card: social_content.Card, when: datetime) -> social_content.Card:
    """Write `time` into post.yaml (other settings kept) and the card's slot.
    Returns the card to save."""
    path = card.folder / social_post.FILE
    if path.is_symlink() or not path.is_file():
        raise SlotError("there is no post.yaml yet: Create makes it")
    package = social_post.load(card.folder)
    if package.problems:
        raise SlotError(package.problems[0])
    stamp = when.isoformat(timespec="seconds")
    data = {"time": stamp, **{k: v for k, v in package.data.items() if k != "time"}}
    social_content.write_file(card.folder, social_post.FILE,
                              yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100))
    card.slot = stamp
    return card


def clear_time(card: social_content.Card) -> None:
    """Take the time out of post.yaml and the card (post.yaml put back if the card can't be saved)."""
    path = card.folder / social_post.FILE
    before = path.read_text(encoding="utf-8")
    package = social_post.load(card.folder)
    data = {k: v for k, v in package.data.items() if k != "time"}
    social_content.write_file(card.folder, social_post.FILE,
                              yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100))
    card.slot = ""
    try:
        social_content.save(card)
    except BaseException:
        social_content.write_file(card.folder, social_post.FILE, before)
        raise


def best_times(brief: str) -> list[str]:
    """Slots named in a trend brief's `## Best times` section, in order, once each."""
    found, inside = [], False
    for line in brief.splitlines():
        if line.startswith("#"):
            inside = bool(BEST.match(line.strip()))
            continue
        if inside:
            for match in re.finditer(r"\b(mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?\s+([01]?\d|2[0-3]):([0-5]\d)\b",
                                     line, re.I):
                slot = f"{match.group(1).lower()} {int(match.group(2)):02d}:{match.group(3)}"
                if slot not in found:
                    found.append(slot)
    return found[:social_calendar.MAX_SLOTS]


def _to_send(package, made: list[dict]) -> int:
    """The Metricool posts Schedule would still make: one per distinct
    caption, less those already made (social_schedule.pending)."""
    groups: dict[str, list[str]] = {}
    for name in package.networks:
        groups.setdefault(package.caption(name), []).append(name)
    posts = [{"networks": names} for names in groups.values()]
    return len(social_schedule.pending(posts, made))


def load_limit(path: Path = CONFIG_FILE) -> int:
    """`monthly_limit` in config/metricool.yaml: posts a month on the plan (Free: 20)."""
    try:
        value = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("monthly_limit")
    except (OSError, ValueError, AttributeError, yaml.YAMLError):
        value = None
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 20


def month(project_folder: Path, now: datetime, limit: int) -> dict:
    """This month's posts: `sent` (in Metricool, by their time), `planned`
    (a time this month, not sent yet, not dropped) and the limit."""
    now = local(now)
    sent = planned = 0
    for package in social_post.find(project_folder):
        when = social_post.publish_time(package)
        if when is None:
            continue
        there = when.astimezone()                   # the laptop's offset at that moment, not today's
        if (there.year, there.month) != (now.year, now.month):
            continue
        made = publish_record.scheduled(package.folder)
        sent += len(made)
        if not _dropped(package.folder) and not social_post.check(package, now):
            planned += _to_send(package, made)      # only what Schedule could still send
    return {"sent": sent, "planned": planned, "limit": limit, "over": sent + planned > limit}
