"""Install or uninstall one free tool from the catalog (G3), as its own process.

The `installer` tool (app/tools/installer.py) runs this with the project as
its working folder, so every install is a run with its log:

    python app/install.py --id <catalog id> [--uninstall] [--notes notes/installs.md]

Fixed methods only. Today: `comfy_models` (each file from its catalog url
into ComfyUI's models folder, under `to`). Never a url that isn't in the
catalog, never plain http, never a path outside the target folder. A file
whose sha256 doesn't match the catalog is deleted and the run fails; an
entry with no sha256 yet prints the one it got, to check and copy into the
catalog. Disk left free never goes under `tool_install.min_free_gb`. One
install at a time (`<tools_root>/install.lock`).

Every install and uninstall is a line in the project's notes/installs.md and
in `<tools_root>/installs.jsonl`, which the automatic-install limit reads.

Exit codes: 0 done, 2 can't be done (bad id, method, path), 3 doesn't fit or
another install is running, 4 a download failed or its hash didn't match.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import urllib.request
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

if __package__ in (None, ""):       # run as a script from the project folder
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import toolfinder               # noqa: E402
from app.heavy_lock import pid_alive     # noqa: E402

CHUNK = 1024 * 1024
USER_AGENT = "AgentHub-installer"


class InstallError(Exception):
    def __init__(self, message: str, code: int = 2):
        super().__init__(message)
        self.code = code


def main(argv: list[str] | None = None, opener=urllib.request.urlopen) -> int:
    parser = argparse.ArgumentParser(description="Install a free tool from config/tool_catalog.yaml")
    parser.add_argument("--id", required=True)
    parser.add_argument("--uninstall", action="store_true")
    parser.add_argument("--notes", default="notes/installs.md")
    parser.add_argument("--catalog", default=str(toolfinder.CATALOG_FILE))
    parser.add_argument("--settings", default=str(toolfinder.SETTINGS_FILE))
    args = parser.parse_args(argv)
    settings = toolfinder.load_settings(Path(args.settings))
    try:
        option = find(toolfinder.load_catalog(Path(args.catalog)), args.id)
        folder = toolfinder.target(option, settings)
        if folder is None:
            raise InstallError("its install folder isn't set (config/settings.yaml tool_install)")
        with install_lock(settings.tools_root or folder):
            if args.uninstall:
                done = uninstall(option, folder)
            else:
                done = install(option, folder, settings.min_free_gb, opener)
    except InstallError as exc:
        print(f"FAILED: {exc}", file=sys.stderr)
        return exc.code
    record(option, "uninstall" if args.uninstall else "install", done, Path(args.notes), settings)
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


def install(option, folder: Path, min_free_gb: float, opener) -> list[dict]:
    pairs = destinations(option, folder)
    missing = [(entry, dest) for entry, dest in pairs if not dest.is_file()]
    need_gb = sum(toolfinder._number(entry.get("size_gb")) or 0 for entry, _ in missing)
    free_gb = toolfinder._free_gb(folder)
    if free_gb is not None and free_gb - need_gb < min_free_gb:
        raise InstallError(f"{need_gb:g} GB would leave {free_gb - need_gb:.0f} GB free, "
                           f"under the {min_free_gb:g} GB kept free", 3)
    done = []
    for entry, dest in pairs:
        expected = str(entry.get("sha256") or "").lower()
        if dest.is_file():
            if expected and sha256(dest) != expected:
                raise InstallError(f"{dest} is there but its sha256 doesn't match the catalog; "
                                   "it was left as it is", 4)
            print(f"HAVE {dest}" + ("" if expected else " (no sha256 in the catalog to check it against)"))
            done.append({"file": str(dest), "sha256": expected, "new": False})
            continue
        got = download(str(entry["url"]), dest, expected, opener)
        done.append({"file": str(dest), "sha256": got, "new": True})
    return done


def download(url: str, dest: Path, expected: str, opener) -> str:
    """Download to <dest>.partial, check the hash, then move it into place."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".partial")
    digest, size, next_report = hashlib.sha256(), 0, 1024 ** 3
    print(f"GET {url}", flush=True)
    try:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with opener(request, timeout=60) as response, open(partial, "wb") as out:
            while chunk := response.read(CHUNK):
                out.write(chunk)
                digest.update(chunk)
                size += len(chunk)
                if size >= next_report:
                    print(f"  {size / 1024 ** 3:.1f} GB", flush=True)
                    next_report += 1024 ** 3
    except OSError as exc:      # urllib's errors are OSErrors
        partial.unlink(missing_ok=True)
        raise InstallError(f"download of {url} failed: {exc}", 4) from None
    got = digest.hexdigest()
    if expected and got != expected:
        partial.unlink(missing_ok=True)
        raise InstallError(f"{dest.name}: sha256 {got} doesn't match the catalog's {expected}; deleted", 4)
    os.replace(partial, dest)
    print(f"FILE {dest} {size / 1024 ** 3:.2f} GB sha256 {got}"
          + ("" if expected else " (not in the catalog yet: check it, then add it)"), flush=True)
    return got


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        while chunk := source.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def uninstall(option, folder: Path) -> list[dict]:
    """Delete the files the catalog lists for it, and nothing else."""
    done = []
    for _, dest in destinations(option, folder):
        for path in (dest, dest.with_name(dest.name + ".partial")):
            if path.is_file():
                path.unlink()
                print(f"DELETED {path}")
                done.append({"file": str(path)})
    if not done:
        print(f"Nothing of {option.id} was installed.")
    return done


@contextmanager
def install_lock(root: Path):
    """One install at a time; a lock left by a process that died is cleared."""
    root.mkdir(parents=True, exist_ok=True)
    lock = root / "install.lock"
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        try:
            holder = int(lock.read_text(encoding="utf-8").strip() or 0)
        except (OSError, ValueError):
            holder = 0
        if holder and pid_alive(holder):
            raise InstallError(f"another install is running (pid {holder})", 3) from None
        lock.unlink(missing_ok=True)
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        out.write(str(os.getpid()))
    try:
        yield
    finally:
        lock.unlink(missing_ok=True)


def record(option, action: str, done: list[dict], notes: Path, settings) -> None:
    """A line in the project's notes and in the hub's install log."""
    now = datetime.now(timezone.utc)
    new_gb = sum(toolfinder._number(entry.get("size_gb")) or 0 for entry in option.files) \
        if action == "install" and any(d.get("new") for d in done) else 0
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
    if settings.tools_root is None:
        return
    try:
        settings.tools_root.mkdir(parents=True, exist_ok=True)
        with open(settings.tools_root / "installs.jsonl", "a", encoding="utf-8") as out:
            out.write(json.dumps({"time": now.isoformat(), "action": action, "id": option.id,
                                  "new_gb": new_gb, "files": done}) + "\n")
    except OSError as exc:
        print(f"Could not write the install log: {exc}", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
