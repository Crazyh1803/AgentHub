"""Loads config/settings.yaml and creates the folders it names.

Config files in git hold the defaults. What is personal to this computer (RV1:
the phone address, the choices made on the Settings page) goes in a
`<name>.local.yaml` beside them, which git ignores: `read_config()` lays it
over the defaults, `save_local()` writes it.
"""

import json
import os
import re
import sys
import threading
from dataclasses import dataclass
from pathlib import Path

import yaml
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
SETTINGS_FILE = ROOT / "config" / "settings.yaml"
LOCAL_HEADER = ("# This computer's own values, over the file of the same name without .local.\n"
                "# Never committed (git ignores it). The Settings page writes here.\n")
_save_lock = threading.Lock()       # two saves at once never lose one's change


@dataclass(frozen=True)
class Settings:
    projects_root: Path
    db_path: Path
    default_theme: str
    close_with_browser: bool = True
    hub_url: str = ""               # the hub's address from the phone (PA2); empty: none
    keep_awake: str = "plugged_in"  # phone.keep_awake (PA7): plugged_in or off


def load_settings(path: Path = SETTINGS_FILE, root: Path = ROOT) -> Settings:
    """Read the settings file and its local one. `~` is expanded; relative
    paths are under `root`."""
    raw = read_config(path)
    return Settings(
        projects_root=_resolve(raw["projects_root"], root),
        db_path=_resolve(raw["db_path"], root),
        default_theme=raw["default_theme"],
        close_with_browser=bool(raw.get("close_with_browser", True)),
        hub_url=str(raw.get("hub_url") or ""),
        keep_awake=_keep_awake(raw.get("phone")),
    )


def _keep_awake(phone) -> str:
    """phone.keep_awake: plugged_in (also when missing) or off. YAML reads a
    bare `off` as false, so false means off too. A `phone:` that isn't a
    section is reported and ignored, never a hub that won't start."""
    if phone is not None and not isinstance(phone, dict):
        print("Agent Hub: settings.yaml: phone: should hold keep_awake: on its own line; ignored",
              file=sys.stderr)
        phone = {}
    value = (phone or {}).get("keep_awake")
    if value is None:
        return "plugged_in"
    if value is False:
        return "off"
    return str(value).strip()


def save_theme(theme: str, path: Path = SETTINGS_FILE) -> None:
    """Save `default_theme` for this computer."""
    save_local(path, "default_theme", theme)


def save_close_with_browser(on: bool, path: Path = SETTINGS_FILE) -> None:
    """Save `close_with_browser` (v0.4 L3); it takes effect at the next start."""
    save_local(path, "close_with_browser", on)


def save_hub_url(url: str, path: Path = SETTINGS_FILE) -> None:
    """Save `hub_url` (PA2). Pass it through `clean_hub_url()` first."""
    save_local(path, "hub_url", url)


def clean_hub_url(text: str) -> tuple[str, str | None]:
    """(url, None) for an empty value or an http(s) address with no path,
    query or login, without its trailing slash; ("", why not) otherwise."""
    text = text.strip().rstrip("/")
    if not text:
        return "", None
    bad = "", "Give the address only, like https://laptop.example.ts.net"
    if any(c.isspace() or not c.isprintable() or c in '"\'#\\?' for c in text):
        return bad
    try:
        parts = urlsplit(text)
        parts.port                       # raises on a bad port
    except ValueError:
        return bad
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.path
            or parts.query or parts.fragment or "@" in parts.netloc):
        return bad
    if parts.port == {"http": 80, "https": 443}[parts.scheme]:    # browsers leave it out of Origin
        host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
        text = f"{parts.scheme}://{host}"
    return text, None


def local_file(path: Path) -> Path:
    """The git-ignored file of personal values beside a tracked config file:
    settings.yaml -> settings.local.yaml."""
    return path.with_name(f"{path.stem}.local{path.suffix}")


def read_config(path: Path) -> dict:
    """A config file with this computer's own values (`local_file()`) laid
    over it: a section is merged key by key, anything else is replaced.
    Either file may be missing, not both. Raises OSError or yaml.YAMLError."""
    files = [f for f in (path, local_file(path)) if f.is_file()] or [path]
    merged: dict = {}
    for file in files:
        merged = _merge(merged, _mapping(file.read_bytes(), file.name))
    return merged


def save_local(path: Path, key: str, value) -> None:
    """Set one top-level key in `local_file(path)`, keeping its other lines;
    the tracked file is never written. Raises ValueError, changing nothing,
    if either file can't be read. A reader never sees half a file (written
    beside it, then swapped in)."""
    target = local_file(path)
    entry = f"{key}: {json.dumps(value, ensure_ascii=False)}"       # JSON is valid YAML
    # The key's line, and a block's indented or "- ..." lines under it;
    # comments at the end of those belong to what follows and stay.
    old_entry = re.compile(rf"^{re.escape(key)}[ \t]*:.*(?:\n(?:[ \t]+\S.*|-.*))*", re.MULTILINE)
    with _save_lock:
        try:
            if path.is_file():
                _mapping(path.read_bytes(), path.name)
            before = _mapping(target.read_bytes(), target.name) if target.is_file() else {}
            text = target.read_text(encoding="utf-8") if target.is_file() else LOCAL_HEADER
            text, count = old_entry.subn(lambda m: entry + _last_comments(m.group()), text, count=1)
            if count == 0:
                text = text.rstrip("\n") + f"\n{entry}\n"
            if _mapping(text.encode("utf-8"), target.name) != {**before, key: value}:
                raise yaml.YAMLError(f"{target.name} has an unusual {key} entry")
        except yaml.YAMLError as exc:
            name = path.name if str(exc).startswith(f"{path.name} ") else target.name
            raise ValueError(f"{name} can't be read; fix it by hand, then try again.") from exc
        temporary = target.with_name(target.name + ".tmp")
        temporary.write_text(text, encoding="utf-8", newline="\n")
        os.replace(temporary, target)


def _last_comments(block: str) -> str:
    """The comment lines a block ends with, each after its newline."""
    lines = block.split("\n")
    end = len(lines)
    while end > 1 and lines[end - 1].lstrip().startswith("#"):
        end -= 1
    return "".join(f"\n{line}" for line in lines[end:])


def _mapping(data: bytes, name: str) -> dict:
    """A config file's `key: value` lines; yaml.YAMLError, starting with the
    file's name, for anything else."""
    try:
        raw = yaml.safe_load(data.decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise yaml.YAMLError(f"{name} can't be read: {exc}") from exc
    if raw is not None and not isinstance(raw, dict):
        raise yaml.YAMLError(f"{name} should hold `key: value` lines")
    return raw or {}


def _merge(base: dict, over: dict) -> dict:
    both = {key: _merge(base[key], value) if isinstance(value, dict) and isinstance(base.get(key), dict) else value
            for key, value in over.items()}
    return {**base, **both}


def ensure_folders(settings: Settings) -> None:
    """Create the projects folder and the database's folder if missing."""
    settings.projects_root.mkdir(parents=True, exist_ok=True)
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)


def _resolve(value: str, root: Path) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else root / path
