"""Backups of the hub's own memory, and restoring one (RV2, 2026-12-20).

One zip per backup in `<data folder>/backups` (or `backups.folder` in
settings): hub.db, copied with SQLite's own backup call so it is whole even
while runs go on, the `config/*.local.yaml` files, and manifest.json. Made
once a day, when the hub starts on other code than the newest backup's
(before the database is changed for it: without that one the hub doesn't
start), before a restore, and on the
button. A new backup is checked before it counts, and only then are older
ones removed: the newest `keep` daily ones stay, and as many of the rest.

A restore swaps hub.db while no hub runs. The button stops the hub, and the
restart helper runs `python -m app.backup restore FILE --then <the hub's own
command>`. By hand, with the hub closed (also when it can't start):

    .venv/Scripts/python -m app.backup list
    .venv/Scripts/python -m app.backup restore FILE

The zips hold what the local files hold (the Telegram token, the phone
address), so they stay on this computer. Projects' own files are not in
them. Deleting this module means removing its calls in main.py, the
Backups tab and `id_floor` in db.py.
"""

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import zipfile
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import yaml

from app import instance, restart
from app.db import ID_FLOOR, needs_migration, raise_floor
from app.settings import ROOT, SETTINGS_FILE, load_settings, read_config

CONFIG_DIR = ROOT / "config"
KEEP = 14
KINDS = {"daily": "Daily", "upgrade": "Before new hub code", "restore": "Before a restore",
         "manual": "Back up now"}
CHECK_EVERY_S = 600
COPY_S = 60                     # a database busy for longer than this fails the backup
LAST_RESTORE = "last-restore.json"      # beside hub.db: how the last restore went
_STAMP = "%Y-%m-%d_%H%M%S"
_NAME = re.compile(rf"(\d{{4}}-\d\d-\d\d_\d{{6}})_({'|'.join(KINDS)})\.zip")
_LOCAL = re.compile(r"config/[A-Za-z0-9_-]+\.local\.yaml")
_RUN_FILE = re.compile(r"(\d{1,9})(?:\.md|-brief\.md|-plan\.json)")
_TABLES = {"projects", "tasks", "runs", "assets"}
_lock = threading.Lock()        # one backup at a time
_problem = ""                   # why the last automatic backup failed; "" once one works


class BackupError(Exception):
    """A backup or restore that did not happen, in words for the page."""


class Damaged(BackupError):
    """The file is not a whole hub database."""


@dataclass(frozen=True)
class Backup:
    path: Path
    made: datetime      # local time
    kind: str
    size: int

    @property
    def label(self) -> str:
        return KINDS[self.kind]

    @property
    def mb(self) -> str:
        return f"{self.size / 1_000_000:.1f} MB"


# --- where, and which ------------------------------------------------------------

def load_config(path: Path = SETTINGS_FILE) -> tuple[Path | None, int]:
    """`backups:` in settings: (folder or None for the default, keep)."""
    try:
        raw = read_config(path).get("backups")
    except (OSError, yaml.YAMLError):
        raw = None
    raw = raw if isinstance(raw, dict) else {}
    folder, keep = raw.get("folder"), raw.get("keep")
    if not isinstance(keep, int) or isinstance(keep, bool) or keep < 1:
        keep = KEEP
    if not isinstance(folder, str) or not folder.strip():
        return None, keep
    named = Path(folder.strip()).expanduser()
    return (named if named.is_absolute() else ROOT / named), keep


def folder_for(db_path: Path) -> Path:
    return load_config()[0] or _default_folder(db_path)


def _default_folder(db_path: Path) -> Path:
    return db_path.parent / "backups"


def backups(db_path: Path) -> list[Backup]:
    """Every backup, newest first, also those made beside the database while
    the chosen folder was missing or before it was chosen. Other files are
    left out. One entry per name, the chosen folder's first: the two may be
    the same folder by another path, or hold copies."""
    found, files = [], {}
    for folder in (_default_folder(db_path), folder_for(db_path)):
        try:
            files |= {file.name: file for file in folder.iterdir()}
        except OSError:
            continue
    for file in files.values():
        match = _NAME.fullmatch(file.name)
        try:
            if match and file.is_file():
                found.append(Backup(file, datetime.strptime(match[1], _STAMP), match[2], file.stat().st_size))
        except (OSError, ValueError):
            continue
    return sorted(found, key=lambda b: b.path.name, reverse=True)


def find(db_path: Path, name: str) -> Backup:
    for backup in backups(db_path):
        if backup.path.name == name:
            return backup
    raise BackupError("That backup is no longer there. Reload the page.")


# --- making one ------------------------------------------------------------------

def make(db_path: Path, kind: str, now: datetime | None = None, folder: Path | None = None) -> Backup:
    """Make and check one backup (in the chosen folder, or `folder`), then
    remove those past `keep`. Raises BackupError, leaving every older backup
    in place."""
    try:
        with _lock:
            return _make(db_path, kind, now or datetime.now(), folder or folder_for(db_path))
    except Damaged as exc:
        raise Damaged(f"The backup could not be made: {exc}.") from exc
    except (OSError, sqlite3.Error, zipfile.BadZipFile) as exc:
        raise BackupError(f"The backup could not be made: {exc}") from exc


def _make(db_path: Path, kind: str, now: datetime, folder: Path) -> Backup:
    folder.mkdir(parents=True, exist_ok=True)
    _clear_leftovers(folder)
    while (target := folder / f"{now.strftime(_STAMP)}_{kind}.zip").exists():
        now += timedelta(seconds=1)
    with tempfile.TemporaryDirectory(prefix=".making-", dir=folder) as scratch:
        copy, part = Path(scratch) / "hub.db", Path(scratch) / "backup.zip"
        _copy_database(db_path, copy)
        _check(copy)
        with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as out:
            out.write(copy, "hub.db")
            for file in sorted(CONFIG_DIR.glob("*.local.yaml")):
                if _LOCAL.fullmatch(f"config/{file.name}"):
                    out.write(file, f"config/{file.name}")
            out.writestr("manifest.json", json.dumps(
                {"made": now.isoformat(timespec="seconds"), "kind": kind, "code": instance.code_version()}))
        with zipfile.ZipFile(part) as check:
            if (bad := check.testzip()) is not None:
                raise BackupError(f"The backup could not be made: {bad} was not written correctly.")
        os.replace(part, target)
    _prune(db_path)
    return Backup(target, now, kind, target.stat().st_size)


def _copy_database(source: Path, target: Path) -> None:
    if not source.is_file():
        raise BackupError(f"There is no database at {source}.")
    # rw, not ro: SQLite may first have to finish what a crash left; never creates the file.
    deadline = time.monotonic() + COPY_S

    def in_time(*_) -> None:        # called after every try, also while the database is locked
        if time.monotonic() > deadline:
            raise BackupError(f"The backup could not be made: the database stayed busy for {COPY_S} seconds.")

    try:
        with closing(sqlite3.connect(f"{source.resolve().as_uri()}?mode=rw", uri=True, timeout=5)) as old, \
                closing(sqlite3.connect(target)) as new:
            old.backup(new, progress=in_time)
    except sqlite3.OperationalError:
        raise
    except sqlite3.DatabaseError as exc:
        raise Damaged(f"the database is damaged ({exc})") from exc


def _check(database: Path) -> None:
    """Raise unless the file is a whole hub database."""
    try:
        with closing(sqlite3.connect(database)) as conn:
            said = conn.execute("PRAGMA quick_check(1)").fetchone()[0]
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    except sqlite3.OperationalError:
        raise                       # a full disk or a lock says nothing about the file
    except sqlite3.DatabaseError as exc:
        raise Damaged(f"the database is damaged ({exc})") from exc
    if said != "ok":
        raise Damaged(f"the database is damaged ({said})")
    if not _TABLES <= tables:
        raise Damaged("the file is not a hub database")


def _prune(db_path: Path) -> None:
    """Keep the newest `keep` daily backups and the newest `keep` others, so
    a day of many upgrades never pushes out the daily ones. A file that
    can't be opened as a backup doesn't count and stays."""
    keep = load_config()[1]
    every = [b for b in backups(db_path) if _opens(b)]
    for group in ([b for b in every if b.kind == "daily"], [b for b in every if b.kind != "daily"]):
        for old in group[keep:]:
            try:
                old.path.unlink()
            except OSError as exc:      # open elsewhere: next time
                print(f"Agent Hub: could not remove an old backup: {exc}", file=sys.stderr)


def _opens(backup: Backup) -> bool:
    """Whole enough to list its contents (a cut-off zip can't). Its sums were
    checked when it was made; reading every backup in full each time would
    hold up the hub's start."""
    try:
        with zipfile.ZipFile(backup.path) as file:
            return "hub.db" in file.namelist()
    except (OSError, zipfile.BadZipFile):
        return False


def _clear_leftovers(folder: Path) -> None:
    """Scratch folders of a backup cut off by a stop, a day later."""
    for scratch in folder.glob(".making-*"):
        try:
            if time.time() - scratch.stat().st_mtime > 86400:
                shutil.rmtree(scratch, ignore_errors=True)
        except OSError:
            continue


# --- on its own ------------------------------------------------------------------

def problem() -> str:
    return _problem


def _try(db_path: Path, kind: str) -> None:
    """An automatic backup: a failure is kept for the pages, never raised."""
    global _problem
    try:
        make(db_path, kind)
        _problem = ""
    except Exception as exc:        # noqa: BLE001 (a backup must never stop the hub)
        _problem = str(exc) or type(exc).__name__
        print(f"Agent Hub: {kind} backup failed: {_problem}", file=sys.stderr)


def before_start(db_path: Path) -> None:
    """Before the hub opens its database: back it up if this is other code
    than the newest backup was made under (or there is none yet), or if it
    will migrate the database (RV13: an older backup was restored, say). Raises
    BackupError if it can't: new code may change the database for good."""
    if not db_path.is_file() or db_path.stat().st_size == 0:
        return                      # a new hub
    newest = next(iter(backups(db_path)), None)
    now = _commit(instance.code_version())
    if newest is not None and (not now or _commit(_made_under(newest)) == now) and not _will_migrate(db_path):
        return
    try:
        make(db_path, "upgrade")
    except BackupError as exc:
        if folder_for(db_path) == _default_folder(db_path) or isinstance(exc, Damaged):
            raise BackupError(_NO_START.format(exc)) from exc
        try:                        # the chosen folder: a drive that isn't plugged in, say
            make(db_path, "upgrade", folder=_default_folder(db_path))
        except BackupError as again:
            raise BackupError(_NO_START.format(again)) from again
        print(f"Agent Hub: backed up beside the database instead. {exc}", file=sys.stderr)


def _will_migrate(db_path: Path) -> bool:
    try:
        return needs_migration(db_path)
    except sqlite3.Error:
        return True                 # the backup says what is wrong with it


_NO_START = ("The hub has new code and did not start, because its history could not be backed up first. {} "
             "Nothing was changed. If the disk is full, free some space; if the database is damaged, restore "
             "a backup (README, Backups).")


def _made_under(backup: Backup) -> str:
    try:
        with zipfile.ZipFile(backup.path) as file:
            return str(json.loads(file.read("manifest.json")).get("code", ""))
    except (OSError, ValueError, KeyError, AttributeError, zipfile.BadZipFile):
        return ""


def _commit(code: str) -> str:
    """"main (abc1234)" -> "abc1234": another branch name alone is no new code."""
    match = re.search(r"\(([0-9a-f]+)\)$", code)
    return match[1] if match else ""


def daily_due(db_path: Path, now: datetime) -> bool:
    return not any(b.kind == "daily" and b.made.date() == now.date() and _opens(b)
                   for b in backups(db_path))


def start(db_path: Path) -> Callable[[], None]:
    """The daily backup while the hub runs: at once if today has none, and
    tried again every ten minutes after a failure. Returns its stop."""
    stop = threading.Event()

    def loop() -> None:
        while not stop.is_set():
            try:
                if daily_due(db_path, datetime.now()):
                    _try(db_path, "daily")
            except Exception as exc:        # noqa: BLE001 (never let the timer die)
                print(f"Agent Hub: the backup timer failed: {exc}", file=sys.stderr)
            stop.wait(CHECK_EVERY_S)

    threading.Thread(target=loop, name="hub-backups", daemon=True).start()
    return stop.set


# --- restoring -------------------------------------------------------------------

def restore(db_path: Path, file: Path, with_settings: bool = False) -> str:
    """Put a backup's database in place, and its local settings files if
    asked. The caller holds the database's lock and no hub runs. The current
    state is backed up first; a database too damaged for that is moved
    aside, never deleted. Returns what happened; raises BackupError, with
    the database as it was."""
    incoming = db_path.with_name(db_path.name + ".restoring")
    try:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(file) as source:
            with source.open("hub.db") as packed, open(incoming, "wb") as out:
                shutil.copyfileobj(packed, out, 1024 * 1024)
            local = {name: source.read(name) for name in source.namelist()
                     if with_settings and _LOCAL.fullmatch(name)}
        _check(incoming)
        _raise_floor(incoming, db_path)
        kept = _swap(db_path, incoming)
    except (BackupError, OSError, KeyError, RuntimeError, sqlite3.Error, zipfile.BadZipFile) as exc:
        raise BackupError(f"Nothing was restored: {exc}") from exc
    finally:
        incoming.unlink(missing_ok=True)
    said = f"Restored {file.name}. {kept}"
    if local:
        try:
            for name, data in local.items():
                target = CONFIG_DIR / Path(name).name
                part = target.with_name(target.name + ".tmp")
                part.write_bytes(data)
                os.replace(part, target)
            said += f" Settings files brought back: {', '.join(sorted(Path(n).name for n in local))}."
        except OSError as exc:
            said += f" The settings files were not all brought back: {exc}."
    elif with_settings:
        said += " It held no settings files."
    try:
        if load_settings().db_path.resolve() != db_path.resolve():
            said += " But the settings now name another database, and the hub opens that one."
    except (OSError, KeyError, TypeError, yaml.YAMLError):
        pass                        # the hub says so itself when it starts
    return said


def _swap(db_path: Path, incoming: Path) -> str:
    """Back up what is there now, or set a damaged database aside, and put
    `incoming` in its place. If that fails, everything is put back."""
    kept, moving = "There was no database before.", ["-journal", "-wal", "-shm"]
    stamp = datetime.now().strftime(_STAMP)
    if db_path.is_file():
        try:
            kept = f"The state before it is in {make(db_path, 'restore').path.name}."
        except Damaged:             # anything else, a full disk say, stops the restore
            moving.append("")
            kept = f"The database before it was damaged; it is kept as {db_path.name}.before-{stamp}."
    moved = []
    try:
        # A leftover journal must never be applied to the restored file.
        for end in moving:
            old = db_path.with_name(db_path.name + end)
            if old.exists():
                aside = db_path.with_name(f"{db_path.name}.before-{stamp}{end}")
                os.replace(old, aside)
                moved.append((aside, old))
        os.replace(incoming, db_path)
    except OSError as exc:
        stuck = []
        for aside, old in reversed(moved):
            try:
                os.replace(aside, old)
            except OSError:
                stuck.append(f"{aside.name} back to {old.name}")
        if stuck:
            raise BackupError(f"{exc}. Before starting the hub, rename in {db_path.parent}: "
                              f"{', '.join(stuck)}.") from exc
        raise
    return kept


def _raise_floor(incoming: Path, current: Path) -> None:
    """New runs go on counting after every run there has been: projects'
    folders still hold runs/<id>.md and plans of runs the older database
    doesn't know, and a number used twice would overwrite or adopt them."""
    highest, folders = _seen(incoming)
    if current.is_file():
        try:
            more, others = _seen(current)
            highest, folders = max(highest, more), folders | others
        except sqlite3.DatabaseError:
            pass                    # damaged: the projects' folders still tell
    for folder in folders:
        try:
            names = [entry.name for entry in (Path(folder) / "runs").iterdir()]
        except OSError:
            continue
        highest = max([highest, *(int(m[1]) for m in map(_RUN_FILE.fullmatch, names) if m)])
    with closing(sqlite3.connect(incoming)) as conn, conn:
        conn.execute(ID_FLOOR)
        raise_floor(conn, highest)


def _seen(database: Path) -> tuple[int, set[str]]:
    with closing(sqlite3.connect(database)) as conn:
        highest = conn.execute("SELECT coalesce(max(id), 0) FROM runs").fetchone()[0]
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'id_floor'").fetchone():
            highest = max(highest, conn.execute("SELECT coalesce(max(runs), 0) FROM id_floor").fetchone()[0])
        return highest, {row[0] for row in conn.execute("SELECT path FROM projects")}


def last_restore(db_path: Path) -> dict | None:
    try:
        said = json.loads((db_path.parent / LAST_RESTORE).read_text(encoding="utf-8"))
        return said if isinstance(said, dict) and "message" in said else None
    except (OSError, ValueError):
        return None


def restore_command(db_path: Path, file: Path, with_settings: bool, then: list[str]) -> list[str]:
    """What the restart helper runs in place of the hub: restore, then the
    hub. It names this hub's own database: the setting may have changed since
    the hub started."""
    return [restart._python(), "-m", "app.backup", "restore", str(file.resolve()), "--database", str(db_path.resolve()),
            *(["--with-settings"] if with_settings else []), "--then", *then]


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.backup")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list", help="the backups there are, newest first")
    commands.add_parser("make", help="make one now")
    again = commands.add_parser("restore", help="put one back; the hub must be closed")
    again.add_argument("file", help="a name from `list`, or the path of a backup")
    again.add_argument("--with-settings", action="store_true", help="also its config/*.local.yaml files")
    again.add_argument("--database", type=Path, help=argparse.SUPPRESS)
    again.add_argument("--then", nargs=argparse.REMAINDER, default=[], help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        db_path = getattr(args, "database", None) or load_settings().db_path
    except (OSError, KeyError, yaml.YAMLError) as exc:
        print(f"The settings can't be read: {exc}")
        return 1
    if args.command == "list":
        for b in backups(db_path):
            print(f"{b.path.name}  {b.mb}")
        return 0
    if args.command == "make":
        try:
            print(f"Made {make(db_path, 'manual').path}")
            return 0
        except BackupError as exc:
            print(exc)
            return 1
    return _restore_command(db_path, args)


def _restore_command(db_path: Path, args) -> int:
    ok, locked = False, False
    try:
        instance.lock_database(db_path)
        locked = True
        path = Path(args.file)
        file = path if path.is_file() else find(db_path, args.file).path
        said, ok = restore(db_path, file, args.with_settings), True
    except (BackupError, instance.DatabaseInUse, OSError) as exc:
        said = str(exc)
    except Exception as exc:        # noqa: BLE001 (the hub must still start again below)
        said = f"The restore stopped: {type(exc).__name__}: {exc}"
    finally:
        if locked:
            instance.unlock_database()
    print(said, flush=True)
    try:
        (db_path.parent / LAST_RESTORE).write_text(json.dumps(
            {"ok": ok, "message": said, "when": datetime.now().isoformat(timespec="seconds")}), encoding="utf-8")
    except OSError as exc:
        print(f"Could not note the result: {exc}", flush=True)
    # Worked or not, the hub comes back and its page says which; but never
    # without its database, or it would start an empty one.
    if args.then and db_path.is_file():
        restart.launch(args.then, db_path.parent / "hub-restart.log")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
