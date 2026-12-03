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
their sha256 and size. The automatic-install limit reads it, and uninstall
deletes only those files, and only while they are unchanged: a model that
was already there is never deleted.

Exit codes: 0 done, 2 can't be done (bad id, method, path), 3 doesn't fit or
another install is running, 4 a download failed or didn't check out.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

if __package__ in (None, ""):       # run as a script from the project folder
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import toolfinder               # noqa: E402

CHUNK = 1024 * 1024
GB = 1024 ** 3
USER_AGENT = "AgentHub-installer"
SIZE_SLACK = 0.1            # a download may differ from the catalog's size by this much


class InstallError(Exception):
    def __init__(self, message: str, code: int = 2):
        super().__init__(message)
        self.code = code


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
    parser.add_argument("--notes", default="notes/installs.md")
    parser.add_argument("--catalog", default=str(toolfinder.CATALOG_FILE))
    parser.add_argument("--settings", default=str(toolfinder.SETTINGS_FILE))
    args = parser.parse_args(argv)
    settings = toolfinder.load_settings(Path(args.settings))
    action = "uninstall" if args.uninstall else "install"
    try:
        option = find(toolfinder.load_catalog(Path(args.catalog)), args.id)
        folder = toolfinder.target(option, settings)
        if folder is None:
            raise InstallError("its install folder isn't set (config/settings.yaml tool_install)")
        log = (settings.tools_root or folder) / "installs.jsonl"
        with install_lock(settings.tools_root or folder):
            done: list[dict] = []
            try:
                if args.uninstall:
                    uninstall(option, folder, log, done)
                else:
                    install(option, folder, settings.min_free_gb, opener, done)
            except InstallError:
                if done:        # the files finished before a later one failed
                    record(option, action, done, Path(args.notes), log)
                raise
            record(option, action, done, Path(args.notes), log)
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


def install(option, folder: Path, min_free_gb: float, opener, done: list[dict]) -> None:
    pairs = destinations(option, folder)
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
        got, size = download(str(entry["url"]), dest, expected,
                             toolfinder._number(entry.get("size_gb")), min_free_gb, opener)
        done.append({"file": str(dest), "sha256": got, "bytes": size})


def check_room(folder: Path, need_gb: float, min_free_gb: float) -> None:
    free_gb = toolfinder._free_gb(folder)
    if free_gb is None:
        raise InstallError(f"the free disk space at {folder} couldn't be read", 3)
    if free_gb - need_gb < min_free_gb:
        raise InstallError(f"{need_gb:g} GB would leave {free_gb - need_gb:.0f} GB free, "
                           f"under the {min_free_gb:g} GB kept free", 3)


def download(url: str, dest: Path, expected: str, size_gb: float | None, min_free_gb: float,
             opener) -> tuple[str, int]:
    """Download into a new temporary file beside dest, check it, then move
    it into place. Returns (sha256, bytes)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=dest.parent, prefix=f".{dest.name}.", suffix=".partial")
    temp = Path(temp_name)
    digest, size, next_check = hashlib.sha256(), 0, GB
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
                    print(f"  {size / GB:.1f} GB", flush=True)
                    check_room(dest.parent, 0, min_free_gb)
                    next_check += GB
        if length is not None and size != length:
            raise InstallError(f"{dest.name}: got {size} bytes, the server said {length}", 4)
        if size_gb and abs(size / GB - size_gb) > max(SIZE_SLACK * size_gb, 0.01):
            raise InstallError(f"{dest.name}: got {size / GB:.2f} GB, the catalog says {size_gb:g}", 4)
        got = digest.hexdigest()
        if expected and got != expected:
            raise InstallError(f"{dest.name}: sha256 {got} doesn't match the catalog's {expected}", 4)
        os.replace(temp, dest)
    except OSError as exc:      # urllib's errors are OSErrors
        raise InstallError(f"download of {url} failed: {exc}", 4) from None
    finally:
        temp.unlink(missing_ok=True)
    print(f"FILE {dest} {size / GB:.2f} GB sha256 {got}"
          + ("" if expected else " (not in the catalog yet: check it, then add it)"), flush=True)
    return got, size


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


def written_by_installer(log: Path, option_id: str) -> dict[str, str]:
    """file -> sha256 for the files installs of this option wrote, less
    those uninstalled since."""
    files: dict[str, str] = {}
    try:
        lines = log.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return files
    for line in lines:
        try:
            entry = json.loads(line)
            if entry.get("id") != option_id:
                continue
            for item in entry.get("files") or []:
                if entry.get("action") == "install" and item.get("sha256"):
                    files[item["file"]] = item["sha256"]
                elif entry.get("action") == "uninstall":
                    files.pop(item.get("file"), None)
        except (ValueError, AttributeError, TypeError):
            continue
    return files


def uninstall(option, folder: Path, log: Path, done: list[dict]) -> None:
    """Delete the catalog's files that the installer wrote and that are
    unchanged since; keep any other file at those paths."""
    ours = written_by_installer(log, option.id)
    for _, dest in destinations(option, folder):
        if not dest.is_file():
            continue
        if ours.get(str(dest)) and sha256(dest) == ours[str(dest)]:
            dest.unlink()
            print(f"DELETED {dest}")
            done.append({"file": str(dest)})
        else:
            print(f"KEPT {dest}: the hub didn't install it, or it changed since")
    if not done:
        print(f"Nothing of {option.id} that the hub installed is there.")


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


def record(option, action: str, done: list[dict], notes: Path, log: Path) -> None:
    """A line in the project's notes and in the hub's install log."""
    now = datetime.now(timezone.utc)
    new_gb = round(sum(item.get("bytes", 0) for item in done) / GB, 3)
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
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        with open(log, "a", encoding="utf-8") as out:
            out.write(json.dumps({"time": now.isoformat(), "action": action, "id": option.id,
                                  "new_gb": new_gb, "files": done}) + "\n")
    except OSError as exc:
        print(f"Could not write the install log: {exc}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
