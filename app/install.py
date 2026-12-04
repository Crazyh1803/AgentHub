"""Install or uninstall one free tool from the catalog (G3), as its own process.

The `installer` tool (app/tools/installer.py) runs this with the project as
its working folder, so every install is a run with its log:

    python app/install.py --id <catalog id> [--uninstall] [--notes notes/installs.md]

Fixed methods only. Today: `comfy_models` (each file from its catalog url
into ComfyUI's models folder, under `to`). Never a url that isn't in the
catalog, never plain http (redirects included), never a path outside the
target folder. Each file is downloaded to a new temporary file beside it,
checked (its length against the server's and the catalog's size, its sha256
against the catalog's; an entry with none prints the one it got, to check
and copy into the catalog) and only then moved into place. Disk left free
never goes under `tool_install.min_free_gb`, checked before and during the
download. One install at a time: an OS file lock on
`<tools_root>/install.lock`, released by the OS if the process dies.

Every install and uninstall is a line in the project's notes/installs.md and
in `<tools_root>/installs.jsonl`: the files the installer itself wrote, with
their sha256, size, file identity (device and file ID) and a random mark
stored on the file itself (an NTFS stream or xattr, kept by links and
renames, never on a new file). A file is logged as
"pending" before it is put in place and as "install" after; a run that died
in between is settled at the next run (under the lock) by that identity.
Every temporary file (a download, a file moved aside to uninstall) is
logged before it exists; one a dead run left is removed, or put back where
it came from, at the next run. Only those logged paths are ever touched. The automatic-install limit reads the log, and uninstall
deletes only those files, and only while they are the same file, unchanged:
a model that was already there, or a copy put back by hand, is never deleted.
Files logged without the mark (before marks were, or where it couldn't be
written) are listed as LEGACY and deleted only with --legacy, and then only
if the logged file ID (when there is one) and sha256 still match.

Exit codes: 0 done, 2 can't be done (bad id, method, path), 3 doesn't fit or
another install is running, 4 a download failed or didn't check out.
"""
from __future__ import annotations

import argparse
import email.utils
import hashlib
import http.client
import json
import os
import random
import re
import shutil
import stat
import sys
import time
import urllib.error
import uuid
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

if __package__ in (None, ""):       # run as a script from the project folder
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import heavy_lock, toolfinder   # noqa: E402

CHUNK = 1024 * 1024
GB = 1024 ** 3
USER_AGENT = "AgentHub-installer"
SIZE_SLACK = 0.1            # a download may differ from the catalog's size by this much
RENAME_NEVER_REPLACES = os.name == "nt"    # elsewhere a folder rename can replace an empty one
MARK = "agenthub.owner"     # the stream (or xattr) that tags a file the hub installed
ROOM_EVERY = 256 * 1024 * 1024  # free disk is checked again after this many bytes
ATTEMPTS = 3                # a download that fails on the network is tried this often
BACKOFF_S = 5               # then 5, 10 s (plus up to half again), or the server's Retry-After
MAX_WAIT_S = 120
sleep = time.sleep          # tests replace it


class InstallError(Exception):
    def __init__(self, message: str, code: int = 2):
        super().__init__(message)
        self.code = code


class Retry(Exception):
    """A network failure worth trying again; `after` is the server's Retry-After."""

    def __init__(self, message: str, after: float | None = None):
        super().__init__(message)
        self.after = after


class HttpsOnly(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only to another https url."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.lower().startswith("https://"):
            raise InstallError(f"{req.full_url} redirects to {newurl}, which isn't https", 4)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def https_opener(request, timeout):
    return urllib.request.build_opener(HttpsOnly).open(request, timeout=timeout)


def main(argv: list[str] | None = None, opener=https_opener) -> int:
    parser = argparse.ArgumentParser(description="Install a free tool from config/tool_catalog.yaml")
    parser.add_argument("--id", required=True)
    parser.add_argument("--uninstall", action="store_true")
    parser.add_argument("--expect", default="",
                        help="with --uninstall: the confirm_token() of the files the person confirmed; "
                             "nothing is deleted if they changed since")
    parser.add_argument("--legacy", action="store_true",
                        help="with --uninstall: also delete files logged before identities were, "
                             "if their sha256 still matches")
    parser.add_argument("--auto", action="store_true",
                        help="an automatic install (G3b): every auto_install rule is checked "
                             "again under the install lock; nothing is installed if one fails")
    parser.add_argument("--notes", default="notes/installs.md")
    parser.add_argument("--catalog", default=str(toolfinder.CATALOG_FILE))
    parser.add_argument("--settings", default=str(toolfinder.SETTINGS_FILE))
    args = parser.parse_args(argv)
    settings = toolfinder.load_settings(Path(args.settings))
    action = "uninstall" if args.uninstall else "install"
    try:
        catalog = toolfinder.load_catalog(Path(args.catalog))
        option = find(catalog, args.id)
        folder = toolfinder.target(option, settings)
        if folder is None:
            raise InstallError("its install folder isn't set (config/settings.yaml tool_install)")
        log = toolfinder.install_log(settings) or folder / "installs.jsonl"
        with install_lock(settings.tools_root or folder):
            done: list[dict] = []    # each also in the journal as soon as it is done
            try:
                stuck = settle_pending(log)
                pairs = destinations(option, folder)    # resolved once: what is checked is used
                for _, dest in pairs:
                    if _key(dest) in stuck:
                        raise InstallError(f"{dest}: a file the hub moved aside ({stuck[_key(dest)]}) "
                                           "isn't settled yet; nothing was changed, try again", 4)
                if args.uninstall:
                    with comfy_lock():      # no ComfyUI job (any project, agent or ak-comfy) meanwhile
                        if args.expect and confirm_token(log, option.id) != args.expect:
                            raise InstallError(f"{option.id}'s files changed since you confirmed; "
                                               "scan again and confirm what is there now", 4)
                        uninstall(option, pairs, log, done, legacy=args.legacy,
                                  shared=shared_files(option, catalog, settings, log))
                else:
                    if args.auto:
                        reasons = toolfinder.auto_reasons(
                            option, toolfinder.load_auto_rules(Path(args.settings)), settings)
                        if reasons:
                            raise InstallError("not installed by itself: " + "; ".join(reasons), 4)
                    install(option, folder, pairs, settings.min_free_gb, opener, log, done)
            except OSError as exc:
                raise InstallError(str(exc), 4) from None
            finally:
                note(option, action, done, Path(args.notes))
    except InstallError as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return exc.code
    return 0


def find(catalog: dict, option_id: str) -> toolfinder.Option:
    for options in catalog.values():
        for option in options:
            if option.id == option_id:
                if not option.free:
                    raise InstallError(f"{option_id} is a paid service: nothing to install")
                if option.method != "comfy_models":
                    raise InstallError(f"{option_id} uses {option.method or 'no method'}, "
                                       "which the installer doesn't do yet (only comfy_models)")
                return option
    raise InstallError(f"no option {option_id} in the tool catalog")


def destinations(option: toolfinder.Option, folder: Path) -> list[tuple[dict, Path]]:
    """Each catalog file and where it goes, refusing any that would leave the folder."""
    base = folder.resolve()
    pairs = []
    for entry in option.files:
        url, to = str(entry.get("url") or ""), str(entry.get("to") or "")
        if not url.startswith("https://"):
            raise InstallError(f"{to or '?'}: only https urls are downloaded, not {url or 'none'}")
        dest = (base / to).resolve()
        if not to or not dest.is_relative_to(base) or dest == base:
            raise InstallError(f"{to or '?'} is not a file inside {base}")
        pairs.append((entry, dest))
    if not pairs:
        raise InstallError(f"{option.id} lists no files")
    return pairs


def install(option, folder: Path, pairs: list[tuple[dict, Path]], min_free_gb: float, opener,
            log: Path, done: list[dict]) -> None:
    missing = [(entry, dest) for entry, dest in pairs if not dest.is_file()]
    need_gb = sum(toolfinder._number(entry.get("size_gb")) or 0 for entry, _ in missing)
    check_room(folder, need_gb, min_free_gb)
    for entry, dest in pairs:
        expected = str(entry.get("sha256") or "").lower()
        if dest.is_file():
            if expected and sha256(dest) != expected:
                raise InstallError(f"{dest} is there but its sha256 doesn't match the catalog; "
                                   "it was left as it is", 4)
            print(f"HAVE {dest} (already there; the hub won't delete it)"
                  + ("" if expected else ", no sha256 in the catalog to check it against"))
            continue
        item, temp, spare = download(str(entry["url"]), dest, expected,
                                     toolfinder._number(entry.get("size_gb")), min_free_gb,
                                     opener, log, option.id)
        try:
            try:
                journal(log, "install", option.id, [item])
            except InstallError:
                if _roll_back(dest, temp, spare):   # never leave a file the hub can't account for
                    _temp_done(log, option.id, spare)
                raise
        finally:
            _drop(temp, item)                   # the second link, kept until the file is logged
            _temp_done(log, option.id, temp)
        _temp_done(log, option.id, spare)
        done.append(item)


def _roll_back(dest: Path, temp: Path, spare: Path) -> bool:
    """Take back a published file: move it aside (to a path logged before it
    was published), delete it only if it is the downloaded file, else put
    it back. True when finished; if the run stops first, the next one puts
    whatever was moved back (settle_pending)."""
    try:
        os.rename(dest, spare)
    except FileNotFoundError:
        return True
    if os.path.samefile(spare, temp):
        spare.unlink()
        return True
    return _put_back(spare, dest)


def _drop(temp: Path, item: dict) -> None:
    """Remove the installer's own temporary file: a new random name, made
    with O_EXCL, logged before it existed, and still that file."""
    if _same_file(temp, item):
        temp.unlink(missing_ok=True)


def check_room(folder: Path, need_gb: float, min_free_gb: float) -> None:
    free_gb = _free_gb(folder)
    if free_gb is None:
        raise InstallError(f"the free disk space at {folder} couldn't be read", 3)
    if free_gb - need_gb < min_free_gb:
        raise InstallError(f"{need_gb:g} GB would leave {free_gb - need_gb:.0f} GB free, "
                           f"under the {min_free_gb:g} GB kept free", 3)


def _free_gb(folder: Path) -> float | None:
    """Free disk at the folder (or its nearest existing parent), not rounded."""
    path = Path(folder)
    while not path.exists() and path != path.parent:
        path = path.parent
    try:
        return shutil.disk_usage(path).free / GB
    except OSError:
        return None


def download(url: str, dest: Path, expected: str, size_gb: float | None, min_free_gb: float,
             opener, log: Path, option_id: str) -> tuple[dict, Path, Path]:
    """Download into a new temporary file beside dest, check it, then put it
    in place. A network failure is tried again (ATTEMPTS, with backoff);
    a size, hash or disk failure is not. Returns the journal item (file,
    sha256, bytes, dev, ino, mark), the temporary file (a second link to
    it, kept until the item is logged) and the logged spare path a rollback
    moves it to."""
    for attempt in range(1, ATTEMPTS + 1):
        try:
            return _fetch(url, dest, expected, size_gb, min_free_gb, opener, log, option_id)
        except Retry as exc:
            if attempt == ATTEMPTS:
                raise InstallError(f"download of {url} failed after {ATTEMPTS} tries: {exc}", 4) from None
            wait = exc.after if exc.after is not None else BACKOFF_S * 2 ** (attempt - 1) * (1 + random.random() / 2)
            wait = min(wait, MAX_WAIT_S)
            print(f"  {exc}; trying again in {wait:.0f} s", flush=True)
            sleep(wait)
    raise AssertionError("unreachable")


def _fetch(url: str, dest: Path, expected: str, size_gb: float | None, min_free_gb: float,
           opener, log: Path, option_id: str) -> tuple[dict, Path, Path]:
    dest.parent.mkdir(parents=True, exist_ok=True)
    temp = dest.with_name(f".{dest.name}.{uuid.uuid4().hex}.partial")
    _temp(log, option_id, temp)                 # logged before it exists
    try:
        handle = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    except OSError:
        _temp_done(log, option_id, temp)        # not made: whatever is there isn't ours
        raise
    try:
        _temp(log, option_id, temp, same_as=temp)   # and again with its identity
    except BaseException:
        os.close(handle)
        temp.unlink(missing_ok=True)
        raise
    digest, size, next_check = hashlib.sha256(), 0, ROOM_EVERY
    spare, published = None, False
    print(f"GET {url}", flush=True)
    try:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with os.fdopen(handle, "wb") as out, opener(request, timeout=60) as response:
            length = _length(response)
            if length is not None:
                check_room(dest.parent, length / GB, min_free_gb)
            while chunk := response.read(CHUNK):
                out.write(chunk)
                digest.update(chunk)
                size += len(chunk)
                if size >= next_check:
                    if size // GB != (size - len(chunk)) // GB:
                        print(f"  {size / GB:.1f} GB", flush=True)
                    check_room(dest.parent, 0, min_free_gb)
                    next_check += ROOM_EVERY
        if length is not None and size != length:
            raise Retry(f"got {size} bytes, the server said {length}")
        if size_gb and abs(size / GB - size_gb) > max(SIZE_SLACK * size_gb, 0.01):
            raise InstallError(f"{dest.name}: got {size / GB:.2f} GB, the catalog says {size_gb:g}", 4)
        got = digest.hexdigest()
        if expected and got != expected:
            raise InstallError(f"{dest.name}: sha256 {got} doesn't match the catalog's {expected}", 4)
        check_room(dest.parent, 0, min_free_gb)
        # the link keeps the file's identity and mark, so a run that dies
        # after it can be settled by settle_pending()
        item = {"file": str(dest), "sha256": got, "bytes": size, **identity(temp), "mark": _write_mark(temp)}
        spare = dest.with_name(f".{dest.name}.{uuid.uuid4().hex}.rollback")
        _temp(log, option_id, spare, back=dest, same_as=temp)
        journal(log, "pending", option_id, [item])
        try:
            os.link(temp, dest)     # only if nothing is there: never replaces a file
        except FileExistsError:
            _abort(log, option_id, item)
            raise InstallError(f"{dest} appeared during the download; it was left as it is", 4) from None
        except OSError:
            _abort(log, option_id, item)
            raise
        published = True
    except urllib.error.HTTPError as exc:
        if exc.code == 429 or exc.code >= 500:
            raise Retry(f"HTTP {exc.code}", _retry_after(exc)) from None
        raise InstallError(f"download of {url} failed: HTTP {exc.code} {exc.reason}", 4) from None
    except (OSError, http.client.HTTPException) as exc:   # a dropped connection, a cut-off body, DNS
        raise Retry(str(exc) or type(exc).__name__) from None
    finally:
        if not published:
            temp.unlink(missing_ok=True)
            _temp_done(log, option_id, temp)
            if spare:
                _temp_done(log, option_id, spare)
    print(f"FILE {dest} {size / GB:.2f} GB sha256 {got}"
          + ("" if expected else " (not in the catalog yet: check it, then add it)"), flush=True)
    return item, temp, spare


def _abort(log: Path, option_id: str, item: dict) -> None:
    try:
        journal(log, "abort", option_id, [item])
    except InstallError:
        pass                    # settle_pending() finds the file isn't that one


def _retry_after(exc, now: datetime | None = None) -> float | None:
    """The server's Retry-After: whole seconds or an HTTP date; None if
    missing or malformed (then the usual backoff applies)."""
    headers = getattr(exc, "headers", None)
    value = str(headers.get("Retry-After") or "").strip() if headers is not None else ""
    if re.fullmatch(r"[0-9]+", value):
        return float(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return max(0.0, (when - (now or datetime.now(timezone.utc))).total_seconds())


def _length(response) -> int | None:
    """The server's Content-Length, if it sent one."""
    headers = getattr(response, "headers", None)
    value = headers.get("Content-Length") if headers is not None else None
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        while chunk := source.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def identity(path: Path) -> dict:
    """The file itself, not its name: device and file ID (on NTFS the ID
    carries a sequence number, so a reused record gets a new one)."""
    st = os.lstat(path)
    return {"dev": st.st_dev, "ino": st.st_ino}


def _write_mark(path: Path) -> str | None:
    """Tag the file with a random token that links and renames keep and a
    new file never has: an NTFS stream, or an xattr elsewhere. None if the
    file system can't keep one (then the identity alone decides)."""
    token = uuid.uuid4().hex
    try:
        _store_mark(path, token)
    except OSError as exc:
        print(f"WARNING: {path.name} couldn't be marked as the hub's ({exc}); "
              "uninstall will need action=uninstall-legacy for it", flush=True)
        return None
    return token


def _store_mark(path: Path, token: str) -> None:
    if os.name == "nt":
        with open(f"{path}:{MARK}", "w", encoding="ascii") as out:
            out.write(token)
    elif hasattr(os, "setxattr"):
        os.setxattr(path, f"user.{MARK}", token.encode("ascii"))
    else:
        raise OSError("this system keeps no extra data on files")


def read_mark(path: Path) -> str | None:
    try:
        if os.name == "nt":
            with open(f"{path}:{MARK}", encoding="ascii") as source:
                return source.read().strip()
        if hasattr(os, "getxattr"):
            return os.getxattr(path, f"user.{MARK}").decode("ascii")
    except (OSError, UnicodeDecodeError):
        return None
    return None


def read_journal(log: Path) -> list[dict]:
    """The install log's entries; none if there is no log yet. A log that
    can't be read stops the run (it decides what may be deleted)."""
    try:
        lines = log.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError) as exc:
        raise InstallError(f"the install log {log} couldn't be read: {exc}", 4) from None
    entries = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and isinstance(entry.get("files"), list):
            entries.append(entry)
    return entries


def _items(entries: list[dict]):
    for entry in entries:
        for item in entry["files"]:
            if isinstance(item, dict) and isinstance(item.get("file"), str):
                yield entry.get("action"), entry.get("id"), item


def _key(path: Path) -> str:
    """A path as the file system compares it (case-insensitive on Windows)."""
    return os.path.normcase(os.path.abspath(path))


def settle_pending(log: Path) -> dict[str, str]:
    """Settle what a run that died left: its temporary files first (removed,
    or put back where they came from), then files published but not yet
    logged as installed, which count as the hub's only if they are that
    same file with that sha256."""
    open_items: dict[tuple, dict] = {}
    temps: dict[str, tuple[str, dict]] = {}
    for action, option_id, item in _items(read_journal(log)):
        key = (option_id, item["file"])
        if action == "pending":
            open_items[key] = item
        elif action in ("install", "abort"):
            open_items.pop(key, None)
        elif action == "temp":
            temps[item["file"]] = (option_id, item)     # a later line (with identity) wins
        elif action == "temp_done":
            temps.pop(item["file"], None)
    stuck: dict[str, str] = {}     # destination -> the moved-aside file not settled yet
    for file, (option_id, item) in temps.items():
        try:
            settled = _settle_temp(Path(file), item)
        except OSError as exc:      # report it; runs that don't touch it go on
            print(f"KEPT {file}: couldn't settle it ({exc}); it is checked again next run")
            settled = False
        if settled:
            _temp_done(log, option_id, Path(file))
        elif item.get("back"):      # nothing may be put at its place until it is back
            stuck[_key(Path(item["back"]))] = file
    for (option_id, file), item in open_items.items():
        path = Path(file)
        try:
            ours = _same_file(path, item) and sha256(path) == item.get("sha256")
        except OSError:
            ours = False
        if ours:
            journal(log, "install", option_id, [item])
            print(f"RECOVERED {path}: put in place by a run that stopped before logging it")
        else:
            journal(log, "abort", option_id, [item])
    return stuck


def _temp(log: Path, option_id: str, path: Path, back: Path | None = None,
          same_as: Path | None = None) -> None:
    """Log a temporary file: first before it exists (a new random name, so
    only the installer makes it), then with the identity of the file it is
    (`same_as`), so only that file is ever cleaned up or put back."""
    item = {"file": str(path), **(identity(same_as) if same_as else {})}
    if same_as:
        mark = read_mark(same_as)
        if mark:
            item["mark"] = mark
    if back:
        item["back"] = str(back)
    journal(log, "temp", option_id, [item])


def _temp_done(log: Path, option_id: str, path: Path | None) -> None:
    if path is None:
        return
    try:
        journal(log, "temp_done", option_id, [{"file": str(path)}])
    except InstallError:
        pass                    # the next run checks it again: harmless


def _settle_temp(path: Path, item: dict) -> bool:
    """A temporary file a dead run left. A file moved aside goes back where
    it was, whatever it is (putting back never overwrites or deletes). A
    download is removed only while it is that file, or, if the run stopped
    before logging its identity, while it is still empty (nothing was
    written before that line). True when settled."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return True
    if item.get("back"):
        return _put_back(path, Path(item["back"]))
    if "ino" in item:
        ours = _same_file(path, item)
    else:
        ours = stat.S_ISREG(st.st_mode) and st.st_size == 0
    if ours:
        path.unlink()
        print(f"REMOVED {path}: left by a run that stopped")
    else:
        print(f"KEPT {path}: not the file the hub left there")
    return True


def _put_back(held: Path, dest: Path) -> bool:
    """True when held is back at dest; False when another file is there now
    (held stays, and its log entry stays open, so each run reports it)."""
    if stat.S_ISDIR(os.lstat(held).st_mode):    # a folder swapped in: no hard links
        if not RENAME_NEVER_REPLACES or os.path.lexists(dest):
            print(f"KEPT {held}: {dest} appeared meanwhile, so it stays under that name")
            return False
        os.rename(held, dest)
        print(f"RESTORED {dest}")
        return True
    try:
        os.link(held, dest)     # never over a file that appeared meanwhile
    except FileExistsError:
        if not _same_entry(held, dest):
            print(f"KEPT {held}: {dest} appeared meanwhile, so it stays under that name")
            return False
    held.unlink()               # also finishes a restore that stopped after the link
    print(f"RESTORED {dest}")
    return True


def _same_entry(a: Path, b: Path) -> bool:
    """Two names for the same file, neither a symlink (samefile follows them)."""
    sa, sb = os.lstat(a), os.lstat(b)
    return (stat.S_ISREG(sa.st_mode) and stat.S_ISREG(sb.st_mode)
            and (sa.st_dev, sa.st_ino) == (sb.st_dev, sb.st_ino))


def _same_file(path: Path, item: dict) -> bool:
    """The same file as logged: device and file ID, and the hub's mark when
    one was logged."""
    try:
        if not path.is_file() or identity(path) != {"dev": item.get("dev"), "ino": item.get("ino")}:
            return False
        return not item.get("mark") or read_mark(path) == item["mark"]
    except OSError:
        return False


def _legacy(item: dict) -> bool:
    """Logged without the hub's mark: before marks were, or on a file the
    mark couldn't be written to."""
    return not item.get("mark")


def _legacy_check(item: dict):
    """For --legacy: the logged file identity must match when there is one;
    only entries without any are judged by sha256 alone."""
    def check(held: Path) -> bool:
        if "ino" in item and identity(held) != {"dev": item.get("dev"), "ino": item.get("ino")}:
            return False
        return sha256(held) == item["sha256"]
    return check


@contextmanager
def comfy_lock():
    """The machine-wide heavy-job lock (app/heavy_lock.py) as ComfyUI's
    jobs take it: hub tools, agents' MCP calls and ak-comfy alike."""
    config = heavy_lock.load_config()
    if not config.enabled:
        yield
        return
    try:
        lock = heavy_lock.HeavyLock("comfy", config).__enter__()
    except heavy_lock.LockTimeout as exc:
        raise InstallError(f"a heavy job is still running ({exc}); try again when it has finished", 3) from None
    try:
        yield
    finally:
        lock.__exit__(None, None, None)


def current_files(log: Path, option_id: str) -> list[str]:
    """The files installs of this option logged that are still there."""
    return confirm_snapshot(log, option_id)[0]


def confirm_snapshot(log: Path, option_id: str) -> tuple[list[str], str]:
    """(files, token) from one read of the log: the files installs of this
    option logged that are still there, and what a Remove confirmation for
    exactly those is: each file with the install that logged it (sha256,
    file ID and the random mark), so a reinstall at the same paths needs a
    new confirmation."""
    ours = written_by_installer(log, option_id)
    files = sorted(f for f in ours if Path(f).is_file())
    parts = [[os.path.normcase(f), ours[f].get("sha256"), ours[f].get("dev"), ours[f].get("ino"),
              ours[f].get("mark")] for f in files]
    return files, hashlib.sha256(json.dumps(sorted(parts)).encode("utf-8")).hexdigest()


def confirm_token(log: Path, option_id: str) -> str:
    return confirm_snapshot(log, option_id)[1]


def written_by_installer(log: Path, option_id: str) -> dict[str, dict]:
    """file -> journal item for the files installs of this option wrote,
    less those uninstalled since."""
    files: dict[str, dict] = {}
    for action, entry_id, item in _items(read_journal(log)):
        if entry_id != option_id:
            continue
        if action == "install" and item.get("sha256"):
            files[item["file"]] = item
        elif action == "uninstall":
            files.pop(item["file"], None)
    return files


def uninstalled(log: Path, option_id: str) -> bool:
    """The option's last line in the journal is its uninstall: its files may
    still be there (shared ones), but it isn't installed any more."""
    last = [e.get("action") for e in read_journal(log) if e.get("id") == option_id
            and e.get("action") in ("install", "uninstall")]
    return bool(last) and last[-1] == "uninstall"


def shared_files(option, catalog: dict, settings, log: Path) -> dict[str, str]:
    """Files of this option that another installed comfy_models option lists
    too (G6: the Wan models share their text encoder): path key -> that
    option's id. Removing this one keeps them."""
    shared = {}
    for options in catalog.values():
        for other in options:
            if other.id == option.id or not other.free or other.method != "comfy_models":
                continue
            folder = toolfinder.target(other, settings)
            if folder is None or not toolfinder.installed(other, settings) or uninstalled(log, other.id):
                continue
            try:
                pairs = destinations(other, folder)
            except InstallError:
                continue
            for _, dest in pairs:
                shared.setdefault(_key(dest), other.id)
    return shared


def uninstall(option, pairs: list[tuple[dict, Path]], log: Path, done: list[dict],
              legacy: bool = False, shared: dict[str, str] | None = None) -> None:
    """Delete the catalog's files that the installer wrote, while they are
    the same file and unchanged; keep any other file at those paths, and any
    that another installed option uses too (`shared`). A file logged before
    identities were (legacy) is deleted only with --legacy, and then only if
    its sha256 still matches."""
    ours = written_by_installer(log, option.id)
    waiting = []
    shared = shared or {}
    for _, dest in pairs:
        if not dest.is_file():
            continue
        if _key(dest) in shared:
            other = shared[_key(dest)]
            item = ours.get(str(dest))
            if item and not _legacy(item) and _same_file(dest, item):     # the other one owns it now
                journal(log, "install", other, [item], handed_from=option.id)
                journal(log, "uninstall", option.id, [{"file": str(dest)}])
                print(f"KEPT {dest}: {other} is installed and uses it too, so it is {other}'s now")
            else:
                print(f"KEPT {dest}: {other} is installed and uses it too")
            waiting.append(dest)
            continue
        item = ours.get(str(dest))
        if item and _legacy(item):
            if not legacy:
                waiting.append(dest)
                print(f"LEGACY {dest}: installed without the hub's mark; "
                      f"delete it with the installer tool, action=uninstall-legacy (or --uninstall --legacy)")
                continue
            check = _legacy_check(item)
        elif item and _same_file(dest, item):
            check = lambda held, item=item: _same_file(held, item) and sha256(held) == item["sha256"]  # noqa: E731
        else:
            print(f"KEPT {dest}: the hub didn't install it, or it changed since")
            continue
        if _remove_if_ours(dest, check, log, option.id):
            print(f"DELETED {dest}")
            journal(log, "uninstall", option.id, [{"file": str(dest)}])
            done.append({"file": str(dest)})
        else:
            print(f"KEPT {dest}: it changed since the hub installed it")
    if not done and not waiting:
        print(f"Nothing of {option.id} that the hub installed is there.")
    journal(log, "uninstall", option.id, [])       # it's gone, even where shared files stay


def _remove_if_ours(dest: Path, check, log: Path, option_id: str) -> bool:
    """Move the file aside first, so what is checked is what gets deleted;
    put it back if `check` fails or raises. The move is logged first, so a
    run that dies meanwhile puts it back next time."""
    held = dest.with_name(f".{dest.name}.{uuid.uuid4().hex}.uninstall")
    _temp(log, option_id, held, back=dest, same_as=dest)
    os.rename(dest, held)
    try:
        ours = check(held)
        if ours:
            held.unlink()
    except BaseException:
        if _put_back(held, dest):
            _temp_done(log, option_id, held)
        raise
    if not ours and not _put_back(held, dest):
        return False            # left under its held name; the log entry stays open
    _temp_done(log, option_id, held)
    return ours


@contextmanager
def install_lock(root: Path):
    """One install at a time: an OS lock on install.lock, held to the end
    (logging included) and released by the OS if the process dies."""
    root.mkdir(parents=True, exist_ok=True)
    with open(root / "install.lock", "a+b") as lock:
        try:
            _lock(lock)
        except OSError:
            raise InstallError("another install is running", 3) from None
        try:
            yield
        finally:
            _unlock(lock)


def _lock(lock) -> None:
    lock.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(lock) -> None:
    lock.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def journal(log: Path, action: str, option_id: str, files: list[dict], handed_from: str = "") -> None:
    """One line in the hub's install log, written as each file is done; the
    daily limit and uninstall read it. `handed_from`: a file another option
    downloaded becomes this one's (G6, shared files), downloading nothing,
    so it counts 0 GB. Raises InstallError when it can't."""
    entry = {"time": datetime.now(timezone.utc).isoformat(), "action": action, "id": option_id,
             "project": str(Path.cwd()),       # the installer runs in the project's folder
             "new_gb": 0 if handed_from else round(sum(item.get("bytes", 0) for item in files) / GB, 4),
             "files": files}
    if handed_from:
        entry["handed_from"] = handed_from
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a+b") as out:
            if out.seek(0, os.SEEK_END):
                out.seek(-1, os.SEEK_END)
                if out.read(1) != b"\n":
                    out.write(b"\n")      # a line cut off by a killed run stays apart
            out.write((json.dumps(entry) + "\n").encode("utf-8"))
            out.flush()
            os.fsync(out.fileno())
    except OSError as exc:
        raise InstallError(f"the install log {log} couldn't be written: {exc}", 4) from None


def note(option, action: str, done: list[dict], notes: Path) -> None:
    """A line in the project's notes/installs.md (for people; the log above counts)."""
    now = datetime.now(timezone.utc)
    line = (f"- {now:%Y-%m-%d %H:%M} UTC: {action} {option.id} ({option.licence or 'licence unknown'}), "
            + (", ".join(Path(d["file"]).name for d in done) or "nothing to do") + "\n")
    try:
        notes.parent.mkdir(parents=True, exist_ok=True)
        if not notes.exists():
            notes.write_text("# Tools installed by the hub\n\n", encoding="utf-8")
        with open(notes, "a", encoding="utf-8") as out:
            out.write(line)
    except OSError as exc:
        print(f"Could not write {notes}: {exc}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
