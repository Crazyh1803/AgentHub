"""The locked look (AC2, .ai/plans/answerable-checks.md): pictures Dan approved,
kept as the reference for the project's later art.

Locking copies the picture into `assets/look/`, so work on the original can't
change it, and lists it in `assets/look/look.json` (name, file, where it came
from, when). Briefs name the looks (app/packer.py), checks show them beside
the new result, and a run that changes the folder has it put back
(`hold()` and `release()`, around the run in app/runs.py).
"""
import json
import os
import re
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
NONE = "none"               # a step's `look` when it must match none

_lock = threading.Lock()
_held: dict[str, dict[str, bytes]] = {}     # project folder -> its look files as Dan left them, during a run


class LookError(Exception):
    """Why a picture can't be locked, for the page."""


@dataclass(frozen=True)
class Look:
    name: str
    path: str               # relative to the project folder
    source: str = ""
    locked_at: str = ""


def looks(folder: Path) -> list[Look]:
    """The project's approved pictures, by name; one whose file is gone is left out."""
    try:
        rows = json.loads((folder / FOLDER / INDEX).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    found = []
    for row in rows if isinstance(rows, list) else []:
        name, file = (row.get("name"), row.get("file")) if isinstance(row, dict) else (None, None)
        if (isinstance(name, str) and name and isinstance(file, str) and Path(file).name == file
                and Path(file).suffix.lower() in TYPES and (folder / FOLDER / file).is_file()):
            found.append(Look(name, f"{FOLDER}/{file}", str(row.get("source") or ""), str(row.get("locked_at") or "")))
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


def lock(folder: Path, rel: str, name: str) -> tuple[Look, bool]:
    """Keep the picture `rel` as the approved look `name`: (it, whether it
    replaced an earlier one of that name). Raises LookError."""
    name = " ".join(name.split())
    if not re.search(r"\w", name) or len(name) > NAME_CHARS or name.casefold() == NONE:
        raise LookError(f"Give the look a short name (up to {NAME_CHARS} characters), like Hero.")
    root = folder.resolve()
    try:
        source = (root / rel).resolve()
        if not source.is_relative_to(root) or ".git" in (part.casefold() for part in source.relative_to(root).parts) or not source.is_file():
            raise LookError("That picture isn't in the project any more. Reload the page.")
        if source.suffix.lower() not in TYPES:
            raise LookError("Only a PNG, JPG or WebP picture can be locked as a look.")
        if source.stat().st_size > MAX_BYTES:
            raise LookError(f"That picture is over {MAX_BYTES // 1024 // 1024} MB, too big to lock.")
        data = source.read_bytes()
        with _lock:
            kept = looks(folder)
            old = next((look for look in kept if look.name.casefold() == name.casefold()), None)
            taken = {Path(look.path).stem for look in kept if look != old}
            slug = base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "look"
            number = 1
            while slug in taken:
                number += 1
                slug = f"{base}-{number}"
            new = Look(name, f"{FOLDER}/{slug}{source.suffix.lower()}", source.relative_to(root).as_posix(),
                       datetime.now(timezone.utc).isoformat(timespec="seconds"))
            (folder / FOLDER).mkdir(parents=True, exist_ok=True)
            (folder / FOLDER / ".gdignore").touch()         # Godot leaves the folder out of the game
            _write(folder / new.path, data)
            _write_index(folder, [look for look in kept if look != old] + [new])
            if old and old.path != new.path:
                (folder / old.path).unlink(missing_ok=True)
            _now_held(folder)
    except (OSError, ValueError) as exc:
        raise LookError(f"The picture couldn't be saved: {exc}") from exc
    return new, old is not None


def unlock(folder: Path, name: str) -> None:
    """Stop using a look. Its picture stays in the folder. Raises LookError."""
    with _lock:
        kept = [look for look in looks(folder) if look.name.casefold() != name.strip().casefold()]
        try:
            _write_index(folder, kept)
        except OSError as exc:
            raise LookError(f"The look couldn't be removed: {exc}") from exc
        _now_held(folder)


def hold(folder: Path) -> None:
    """A run starts: remember the look files, to put back what it changes."""
    with _lock:
        try:
            _held[_key(folder)] = _files(folder)
        except OSError as exc:
            log.warning(f"the approved look can't be guarded during this run: {exc}")


def release(folder: Path) -> bool:
    """The run ended: put back any look file it changed or deleted (True if
    it had), and drop a list it made up. Never raises. What Dan locked
    meanwhile stays (`_now_held()`)."""
    with _lock:
        was = _held.pop(_key(folder), None)
        if was is None:
            return False
        changed = False
        for name, data in was.items():
            path = folder / FOLDER / name
            try:
                if not path.is_file() or path.read_bytes() != data:
                    changed = True
                    path.parent.mkdir(parents=True, exist_ok=True)
                    _write(path, data)
            except OSError as exc:
                log.warning(f"the approved look {name} couldn't be put back: {exc}")
        try:
            if INDEX not in was and (folder / FOLDER / INDEX).is_file():
                (folder / FOLDER / INDEX).unlink()
                changed = True
        except OSError as exc:
            log.warning(f"a look list made by a run couldn't be removed: {exc}")
        return changed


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
    """The list and the pictures it names."""
    names = [Path(look.path).name for look in looks(folder)]
    index = folder / FOLDER / INDEX
    return {name: (folder / FOLDER / name).read_bytes() for name in [*names, *([INDEX] if index.is_file() else [])]}


def _key(folder: Path) -> str:
    return os.path.normcase(folder.resolve())


def _write_index(folder: Path, found: list[Look]) -> None:
    rows = [{"name": look.name, "file": Path(look.path).name, "source": look.source, "locked_at": look.locked_at}
            for look in found]
    _write(folder / FOLDER / INDEX, (json.dumps(rows, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


def _write(path: Path, data: bytes) -> None:
    temp = path.with_name(f"{path.name}.tmp")
    temp.write_bytes(data)
    os.replace(temp, path)
