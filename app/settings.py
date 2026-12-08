"""Loads config/settings.yaml and creates the folders it names."""

import re
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
SETTINGS_FILE = ROOT / "config" / "settings.yaml"


@dataclass(frozen=True)
class Settings:
    projects_root: Path
    db_path: Path
    default_theme: str
    close_with_browser: bool = True
    hub_url: str = ""               # the hub's address from the phone (PA2); empty: none
    keep_awake: str = "plugged_in"  # phone.keep_awake (PA7): plugged_in or off


def load_settings(path: Path = SETTINGS_FILE, root: Path = ROOT) -> Settings:
    """Read the settings file. `~` is expanded; relative paths are under `root`."""
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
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
    """Change `default_theme` in the settings file, keeping its comments."""
    _save(path, "default_theme", theme)


def save_close_with_browser(on: bool, path: Path = SETTINGS_FILE) -> None:
    """Change `close_with_browser` (v0.4 L3); it takes effect at the next start."""
    _save(path, "close_with_browser", "true" if on else "false")


def save_hub_url(url: str, path: Path = SETTINGS_FILE) -> None:
    """Change `hub_url` (PA2). Pass it through `clean_hub_url()` first."""
    _save(path, "hub_url", f'"{url}"')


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


def _save(path: Path, key: str, value: str) -> None:
    """Set a top-level `key: value` in the file, keeping its comments."""
    text = path.read_text(encoding="utf-8")

    def line(match: re.Match) -> str:       # a function, so `value` is never read as a pattern
        comment_follows = match.string[match.end():match.end() + 1] == "#"
        return f"{key}: {value}" + (" " if comment_follows else "")
    # The old value may be quoted, plain, or empty (then a comment may follow).
    text, count = re.subn(rf'(?m)^{key}:[ \t]*(?:"[^"\n]*"|[^\s#]+)?', line, text)
    if count == 0:
        text = text.rstrip("\n") + f"\n{key}: {value}\n"
    path.write_text(text, encoding="utf-8")


def ensure_folders(settings: Settings) -> None:
    """Create the projects folder and the database's folder if missing."""
    settings.projects_root.mkdir(parents=True, exist_ok=True)
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)


def _resolve(value: str, root: Path) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else root / path
