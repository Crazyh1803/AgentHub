"""Content stages for social projects (social pipeline SP1, Dan 2026-12-17). Pure: no network.

A piece of content is a post folder `posts/<date>-<slug>/` with a hub-owned
`content.yaml` (fixed format; post.yaml stays the Metricool format):

    stage: script            # one of STAGES, or dropped
    format: dan_video        # one of FORMATS
    title: Faceless app demos         # optional (SP3: the script run sets it)
    trend: notes/trends/2026-W51.md   # optional: the brief and trend it came from
    slot: 2026-12-22T18:00:00+01:00   # optional: the planned posting time
    history:                 # one entry per event, newest last
      - {at: 2026-12-17T07:00:00+00:00, event: made, to: script, run: 812}
      - {at: ..., event: dropped, from: script, to: dropped, note: "too similar"}

The board shows one column per stage. `move()` is the only way a stage
changes; it refuses a move the pipeline doesn't allow.
"""

import hashlib
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import yaml

FILE = "content.yaml"
STAGES = ("script", "script_ok", "created", "content_ok", "scheduled", "published")
DROPPED = "dropped"
FORMATS = ("dan_video", "carousel")
# Files a card's revision also covers (SP3): an edit to the script, slides or
# caption makes an old form fail, as an edit to content.yaml does.
TRACKED = ("script.yaml", "slides.yaml", "caption.txt")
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
    "content_ok": {"content_ok", "scheduled", DROPPED},     # approved again after a change (SP5)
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
    title: str = ""
    trend: str = ""
    slot: str = ""
    history: list[dict] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    digest: str = ""          # sha256 of content.yaml as read

    @property
    def name(self) -> str:
        return self.folder.name

    @property
    def revision(self) -> str:
        """The file as read (a hash): a form carries it, so an old form fails after
        any change, even a drop and restore back to the same stage or a hand edit."""
        return self.digest[:16]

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
    """The project's content (posts/*/content.yaml), newest folder first.
    A folder that resolves outside posts/ (a link) is left out."""
    posts = project_folder / "posts"
    folders = sorted((p.parent for p in posts.glob(f"*/{FILE}") if _inside(posts, p.parent)),
                     key=lambda f: f.name, reverse=True)
    return [load(folder) for folder in folders]


def own_folder(folder: Path) -> bool:
    """True if folder is a real folder directly under its posts/ (see _inside)."""
    return folder.parent.name == "posts" and _inside(folder.parent, folder)


def _inside(posts: Path, folder: Path) -> bool:
    """True if folder is a real directory directly under posts/ (not a link
    and not resolving elsewhere), with content.yaml not a link either."""
    try:
        return (not folder.is_symlink() and not (folder / FILE).is_symlink()
                and folder.resolve().parent == posts.resolve())
    except OSError:
        return False


def load(folder: Path) -> Card:
    """Read content.yaml; a file that can't be read is a card with a problem."""
    try:
        raw = (folder / FILE).read_bytes()
        data = yaml.safe_load(raw.decode("utf-8"))
    except (OSError, ValueError, yaml.YAMLError) as exc:     # ValueError: not UTF-8
        return Card(folder, problems=[f"{FILE} can't be read: {exc}"])
    digest = _digest(folder, raw)
    if not isinstance(data, dict):
        return Card(folder, problems=[f"{FILE} must be a mapping (name: value lines)"], digest=digest)
    history = data["history"] if data.get("history") is not None else []    # only a missing one is empty
    card = Card(folder, stage=str(data.get("stage") or ""), format=str(data.get("format") or ""),
                title=str(data.get("title") or ""), trend=str(data.get("trend") or ""), slot=str(data.get("slot") or ""),
                history=history if isinstance(history, list) else [], digest=digest)
    # A broken history blocks moves (a save would rewrite it), never silently dropped.
    if not isinstance(history, list) or not all(isinstance(h, dict) for h in history):
        card.problems.append("history must be a list of entries (at, event, from, to)")
    if card.stage not in STAGES and card.stage != DROPPED:
        card.problems.append(f"stage {card.stage or '(missing)'} is not one of {', '.join(STAGES)}, {DROPPED}")
    if card.format not in FORMATS:
        card.problems.append(f"format {card.format or '(missing)'} is not one of {', '.join(FORMATS)}")
    return card


def _digest(folder: Path, raw: bytes) -> str:
    """content.yaml and the tracked files, as one hash (a missing file counts as missing)."""
    hasher = hashlib.sha256(raw)
    for name in TRACKED:
        try:
            data = (folder / name).read_bytes()
            hasher.update(f"\0{name}\0{len(data)}\0".encode() + data)
        except OSError:
            hasher.update(f"\0{name}\0-".encode())
    return hasher.hexdigest()


def write_file(card_folder: Path, name: str, text: str) -> Path:
    """Write one file in a card's folder through a new temporary file, then
    replace: never follows an existing file or link at that name."""
    if not own_folder(card_folder):
        raise ContentError(f"{card_folder.name} is not a folder of its own under posts/")
    handle, tmp = tempfile.mkstemp(prefix=".hub-", suffix=".tmp", dir=card_folder)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as out:
            out.write(text)
        os.replace(tmp, card_folder / name)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return card_folder / name


def save(card: Card) -> None:
    """Write content.yaml (write_file: a reader never sees half a file, and an
    existing file or link at that name is replaced, never followed)."""
    data = {"stage": card.stage, "format": card.format}
    if card.title:
        data["title"] = card.title
    if card.trend:
        data["trend"] = card.trend
    if card.slot:
        data["slot"] = card.slot
    data["history"] = card.history
    write_file(card.folder, FILE, yaml.safe_dump(data, sort_keys=False, allow_unicode=True))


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
