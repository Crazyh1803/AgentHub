"""The locked look (AC2, .ai/plans/answerable-checks.md): pictures Dan approved,
kept as the reference for the project's later art.

Locking copies the picture into `assets/look/`, so work on the original can't
change it, and lists it in `assets/look/look.json` (name, file, where it came
from, when). Briefs name the looks (app/packer.py), checks show them beside
the new result, and a run that changes the folder has it put back
(`hold()` and `release()`, around the run in app/runs.py). A picture there is
never overwritten: replacing a look adds a file, so an older check still
shows the one its try was made from.
"""
import json
import os
import re
import tempfile
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from app.log import log

FOLDER = "assets/look"
INDEX = "look.json"
TYPES = {".png", ".jpg", ".jpeg", ".webp"}      # what ComfyUI and Telegram both take
MAX_BYTES = 25 * 1024 * 1024
NAME_CHARS = 40
MAX_SHOWN = 3               # beside one result, when a step doesn't say which it must match
NOT_PUT_BACK = "The run changed your approved look, and the hub couldn't put it back yet"
NONE = "none"               # a step's `look` when it must match none

_lock = threading.Lock()
_held: dict[str, dict[str, bytes]] = {}     # project folder -> its look files as Dan left them, during a run
_spoiled: set[str] = set()                  # folders whose look a run changed, put back before it ended
IMAGE_LINE = re.compile(rf"(?mi)^([ \t]*image[ \t]*=[ \t]*)({FOLDER}/[^\r\n]+?)(?=[ \t]*\r?$)")


class LookError(Exception):
    """Why a picture can't be locked, for the page."""


@dataclass(frozen=True)
class Look:
    name: str
    path: str               # relative to the project folder
    source: str = ""
    locked_at: str = ""
    earlier: tuple[str, ...] = ()   # the pictures it replaced


def looks(folder: Path) -> list[Look]:
    """The project's approved pictures, by name; one whose file is gone is left out."""
    try:
        rows = json.loads((_dir(folder) / INDEX).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    found = []
    for row in rows if isinstance(rows, list) else []:
        name, file = (row.get("name"), row.get("file")) if isinstance(row, dict) else (None, None)
        if (isinstance(name, str) and name and isinstance(file, str) and Path(file).name == file
                and Path(file).suffix.lower() in TYPES and (folder / FOLDER / file).is_file()):
            was = row.get("earlier") if isinstance(row.get("earlier"), list) else []
            found.append(Look(name, f"{FOLDER}/{file}", str(row.get("source") or ""), str(row.get("locked_at") or ""),
                              tuple(f"{FOLDER}/{one}" for one in was if isinstance(one, str) and Path(one).name == one)))
    return sorted(found, key=lambda look: look.name.casefold())


def named(folder: Path, name: str | None) -> Look | None:
    wanted = (name or "").strip().casefold()
    return next((look for look in looks(folder) if look.name.casefold() == wanted), None)


def for_step(folder: Path, step: dict) -> list[Look]:
    """What the step's result must match: the look it names (`look`), none if
    it says so, else those its title or input mentions, else all (at most MAX_SHOWN)."""
    wanted = (step.get("look") or "").strip()
    if wanted.casefold() == NONE:
        return []
    one = named(folder, wanted)
    if one:
        return [one]
    found = looks(folder)
    text = f"{step.get('title') or ''}\n{step.get('input') or ''}".casefold()
    mentioned = [look for look in found if look.path.casefold() in text
                 or re.search(rf"(?<!\w){re.escape(look.name.casefold())}(?!\w)", text)]
    return (mentioned or found)[:MAX_SHOWN]


def shown(folder: Path, step: dict) -> list[Look]:
    """What the step's check compares with: the pictures its try was made
    from (`matched`, saved as it started), else `for_step()`."""
    if "matched" not in step:
        return for_step(folder, step)
    return [Look(name, path) for name, path in step["matched"] if (folder / path).is_file()]


def missing(folder: Path, step: dict) -> str:
    """The look a step says it must match, if it isn't locked (any more)."""
    wanted = (step.get("look") or "").strip()
    return "" if not wanted or wanted.casefold() == NONE or named(folder, wanted) else wanted


def with_current(folder: Path, text: str, approved: Look | None) -> str:
    """A tool step's parameters with an `image=` in the look folder brought up
    to date: the look the step must match, whichever the planner wrote; else
    the picture that replaced it."""
    now = {one.casefold(): look.path for look in looks(folder) for one in look.earlier}

    def current(match: re.Match) -> str:
        return match.group(1) + (approved.path if approved else now.get(match.group(2).casefold(), match.group(2)))
    return IMAGE_LINE.sub(current, text)


def lock(folder: Path, rel: str, name: str) -> tuple[Look, bool]:
    """Keep the picture `rel` as the approved look `name`: (it, whether it
    replaced an earlier one of that name). Raises LookError."""
    name = " ".join(name.split())
    if not re.search(r"\w", name) or len(name) > NAME_CHARS or name.casefold() == NONE:
        raise LookError(f"Give the look a short name (up to {NAME_CHARS} characters), like Hero.")
    root = folder.resolve()
    try:
        source = (root / rel).resolve()
        if (not source.is_relative_to(root) or not source.is_file()
                or ".git" in (part.casefold() for part in source.relative_to(root).parts)):
            raise LookError("That picture isn't in the project any more. Reload the page.")
        if source.suffix.lower() not in TYPES:
            raise LookError("Only a PNG, JPG or WebP picture can be locked as a look.")
        if source.stat().st_size > MAX_BYTES:
            raise LookError(f"That picture is over {MAX_BYTES // 1024 // 1024} MB, too big to lock.")
        data = source.read_bytes()
        with _lock:
            _undo_run(folder)
            _dir(folder).mkdir(parents=True, exist_ok=True)
            kept = looks(folder)
            old = next((look for look in kept if look.name.casefold() == name.casefold()), None)
            taken = {path.stem.casefold() for path in _dir(folder).iterdir()}
            slug = base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "look"
            number = 1
            while slug in taken:
                number += 1
                slug = f"{base}-{number}"
            new = Look(name, f"{FOLDER}/{slug}{source.suffix.lower()}", source.relative_to(root).as_posix(),
                       datetime.now(timezone.utc).isoformat(timespec="seconds"),
                       (*old.earlier, old.path) if old else ())
            (_dir(folder) / ".gdignore").touch()         # Godot leaves the folder out of the game
            _write(folder / new.path, data)
            _write_index(folder, [look for look in kept if look != old] + [new])
            _now_held(folder)
    except (OSError, ValueError) as exc:
        raise LookError(f"The picture couldn't be saved: {exc}") from exc
    return new, old is not None


def unlock(folder: Path, name: str) -> None:
    """Stop using a look. Its picture stays in the folder. Raises LookError."""
    with _lock:
        try:
            _undo_run(folder)
            _write_index(folder, [look for look in looks(folder) if look.name.casefold() != name.strip().casefold()])
            _now_held(folder)
        except OSError as exc:
            raise LookError(f"The look couldn't be removed: {exc}") from exc


def hold(folder: Path) -> None:
    """A run starts: remember the look files, to put back what it changes.
    Raises LookError if an earlier run's changes still can't be put back."""
    with _lock:
        if _key(folder) in _held:       # the run before couldn't be undone
            try:
                _undo_run(folder)
            except OSError as exc:
                raise LookError(f"{NOT_PUT_BACK} ({exc})") from exc
        _spoiled.discard(_key(folder))
        try:
            _held[_key(folder)] = _files(folder)
        except OSError as exc:
            _held.pop(_key(folder), None)
            log.warning(f"the approved look can't be guarded during this run: {exc}")


def release(folder: Path) -> bool:
    """The run ended: put back any look file it changed or deleted (True if
    it had), and drop a list it made up. What Dan locked meanwhile stays
    (`_now_held()`). Raises LookError if it can't, and keeps what it
    remembers, for the next run's `hold()`."""
    with _lock:
        try:
            _undo_run(folder)
        except OSError as exc:
            raise LookError(f"{NOT_PUT_BACK} ({exc})") from exc
        _held.pop(_key(folder), None)
        changed = _key(folder) in _spoiled
        _spoiled.discard(_key(folder))
        return changed


def inside(rel: str) -> bool:
    """Whether a project path is in the look folder: a reference, never a run's result."""
    return rel.replace("\\", "/").casefold().startswith(f"{FOLDER}/")


def _undo_run(folder: Path) -> None:
    """During a run: put the look files back as Dan left them. Raises OSError."""
    was = _held.get(_key(folder))
    if was is None:
        return
    place = folder / FOLDER
    if place.is_symlink() or place.is_junction():       # it leads elsewhere: drop the link, not what is there
        _spoiled.add(_key(folder))
        place.rmdir() if place.is_junction() else place.unlink()
    for name, data in was.items():
        path = _dir(folder) / name
        if path.is_symlink() or not path.is_file() or path.read_bytes() != data:
            _spoiled.add(_key(folder))
            path.parent.mkdir(parents=True, exist_ok=True)
            _write(path, data)
    if INDEX not in was and (_dir(folder) / INDEX).is_file():
        _spoiled.add(_key(folder))
        (_dir(folder) / INDEX).unlink()


def brief_section(found: list[Look]) -> str:
    """The looks for an agent's brief ("" if none)."""
    if not found:
        return ""
    return ("The owner approved these pictures. They are the reference for all art of the same thing:\n"
            + "\n".join(f"- {look.name}: {look.path}" for look in found)
            + "\nBefore you make, change or review art of one of them, open its picture and look at it. The result "
              "must match it: face, proportions, outfit, colours, line and shading style. Work from that picture "
              "(edit a copy, or give it to the image tool as image=<its path>); never redraw it from memory or "
              "patch it with parts of other drawings. Compare your result with it side by side before you finish. "
              "If you can't match it, say so and stop instead of delivering something else. "
              f"Never change anything in {FOLDER}/: only the owner does, and the hub puts it back.")


def _now_held(folder: Path) -> None:
    """Dan changed the looks while a run goes: that is what it must not change."""
    if _key(folder) in _held:
        _held[_key(folder)] = _files(folder)


def _files(folder: Path) -> dict[str, bytes]:
    """The list and every picture there: a check may still show one no longer in use."""
    place = _dir(folder)
    if not place.is_dir():
        return {}
    return {path.name: path.read_bytes() for path in place.iterdir()
            if path.is_file() and (path.name == INDEX or path.suffix.lower() in TYPES)}


def _dir(folder: Path) -> Path:
    """The look folder. Raises OSError if a link leads it out of its place."""
    place = folder.resolve() / FOLDER
    if os.path.normcase(place.resolve()) != os.path.normcase(place):
        raise OSError(f"{FOLDER} is a link to another folder")
    return place


def _key(folder: Path) -> str:
    return os.path.normcase(folder.resolve())


def _write_index(folder: Path, found: list[Look]) -> None:
    rows = [{"name": look.name, "file": Path(look.path).name, "source": look.source, "locked_at": look.locked_at,
             "earlier": [Path(path).name for path in look.earlier]} for look in found]
    _write(_dir(folder) / INDEX, (json.dumps(rows, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


def _write(path: Path, data: bytes) -> None:
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=".look-")      # a new file: never through a link
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
        os.replace(temp, path)
    except OSError:
        Path(temp).unlink(missing_ok=True)
        raise
