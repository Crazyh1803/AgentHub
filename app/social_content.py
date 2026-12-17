"""Content stages for social projects (social pipeline SP1, Dan 2026-12-17). Pure: no network.

A piece of content is a post folder `posts/<date>-<slug>/` with a hub-owned
`content.yaml` (fixed format; post.yaml stays the Metricool format):

    stage: script            # one of STAGES, or dropped
    format: dan_video        # one of FORMATS
    trend: notes/trends/2026-W51.md   # optional: the brief and trend it came from
    slot: 2026-12-22T18:00:00+01:00   # optional: the planned posting time
    history:                 # one entry per event, newest last
      - {at: 2026-12-17T07:00:00+00:00, event: made, to: script, run: 812}
      - {at: ..., event: dropped, from: script, to: dropped, note: "too similar"}

The board shows one column per stage. `move()` is the only way a stage
changes; it refuses a move the pipeline doesn't allow.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import yaml

FILE = "content.yaml"
STAGES = ("script", "script_ok", "created", "content_ok", "scheduled", "published")
DROPPED = "dropped"
FORMATS = ("dan_video", "carousel")
LABELS = {"script": "Script", "script_ok": "Script approved", "created": "Created",
          "content_ok": "Content approved", "scheduled": "Scheduled", "published": "Published",
          DROPPED: "Dropped"}
FORMAT_LABELS = {"dan_video": "Digital Dan video", "carousel": "Carousel"}
# What each stage may move to. Changes asked keep the stage (script -> script).
# Scheduled content is in Metricool already, so it can't be dropped here.
MOVES = {
    "script": {"script", "script_ok", DROPPED},
    "script_ok": {"created", DROPPED},
    "created": {"created", "content_ok", DROPPED},
    "content_ok": {"scheduled", DROPPED},
    "scheduled": {"published"},
    "published": set(),
}


class ContentError(ValueError):
    """A content.yaml or a move the pipeline doesn't allow."""


@dataclass
class Card:
    folder: Path
    stage: str = "script"
    format: str = ""
    trend: str = ""
    slot: str = ""
    history: list[dict] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.folder.name

    @property
    def last(self) -> dict:
        return self.history[-1] if self.history else {}

    def can(self, to: str) -> bool:
        return not self.problems and to in allowed(self)


def allowed(card: Card) -> set[str]:
    """The stages this card may move to. A dropped card goes back to where it was."""
    if card.stage == DROPPED:
        before = next((h.get("from") for h in reversed(card.history) if h.get("to") == DROPPED), "")
        return {before} if before in STAGES else set()
    return MOVES.get(card.stage, set())


def restore_to(card: Card) -> str:
    """The stage a dropped card goes back to ("" if it isn't dropped or can't go back)."""
    back = allowed(card) if card.stage == DROPPED and not card.problems else set()
    return next(iter(back), "")


def find(project_folder: Path) -> list[Card]:
    """The project's content (posts/*/content.yaml), newest folder first."""
    folders = sorted((p.parent for p in (project_folder / "posts").glob(f"*/{FILE}")),
                     key=lambda f: f.name, reverse=True)
    return [load(folder) for folder in folders]


def load(folder: Path) -> Card:
    """Read content.yaml; a file that can't be read is a card with a problem."""
    try:
        data = yaml.safe_load((folder / FILE).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        return Card(folder, problems=[f"{FILE} can't be read: {exc}"])
    if not isinstance(data, dict):
        return Card(folder, problems=[f"{FILE} must be a mapping (name: value lines)"])
    history = data.get("history") or []
    card = Card(folder, stage=str(data.get("stage") or ""), format=str(data.get("format") or ""),
                trend=str(data.get("trend") or ""), slot=str(data.get("slot") or ""),
                history=[h for h in history if isinstance(h, dict)] if isinstance(history, list) else [])
    if card.stage not in STAGES and card.stage != DROPPED:
        card.problems.append(f"stage {card.stage or '(missing)'} is not one of {', '.join(STAGES)}, {DROPPED}")
    if card.format not in FORMATS:
        card.problems.append(f"format {card.format or '(missing)'} is not one of {', '.join(FORMATS)}")
    return card


def save(card: Card) -> None:
    """Write content.yaml (through a temporary file, so a reader never sees half)."""
    data = {"stage": card.stage, "format": card.format}
    if card.trend:
        data["trend"] = card.trend
    if card.slot:
        data["slot"] = card.slot
    data["history"] = card.history
    path = card.folder / FILE
    tmp = path.with_suffix(".yaml.tmp")
    tmp.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    tmp.replace(path)


def move(card: Card, to: str, event: str, note: str = "", run: int | None = None,
         now: datetime | None = None) -> Card:
    """Move the card to a stage and add a history line. Raises ContentError if not allowed."""
    if card.problems:
        raise ContentError(f"{card.name}: fix {FILE} first ({card.problems[0]})")
    if to not in allowed(card):
        raise ContentError(f"{card.name} can't go from {LABELS.get(card.stage, card.stage)} "
                           f"to {LABELS.get(to, to)}")
    entry = {"at": (now or datetime.now(timezone.utc)).isoformat(timespec="seconds"),
             "event": event, "from": card.stage, "to": to}
    if note.strip():
        entry["note"] = note.strip()
    if run is not None:
        entry["run"] = run
    card.history.append(entry)
    card.stage = to
    return card


def columns(cards: list[Card]) -> dict[str, list[Card]]:
    """Cards by stage, in pipeline order, then dropped. Unreadable cards go first in script."""
    board: dict[str, list[Card]] = {stage: [] for stage in (*STAGES, DROPPED)}
    for card in cards:
        board[card.stage if card.stage in board else "script"].append(card)
    return board
