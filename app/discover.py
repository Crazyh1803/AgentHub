"""The discovery drawer on the home page (W5, Dan 2026-12-08).

Finds work that is not on the board yet: folders straight under the scan
roots (`config/workbench.yaml` `scan_roots`, editable in Settings) that are
not projects, and Dan's GitHub repos that no project or found folder points
at. A folder can be watched (app/watch.py); a repo can be cloned into a scan
root and watched. Nothing here changes a folder except a clone into a new one.

Deleting this module removes the drawer and the Settings list.
"""

import configparser
import os
import re
import threading
from pathlib import Path

import yaml

from app import github
from app.settings import ROOT

CONFIG_FILE = ROOT / "config" / "workbench.yaml"
DEFAULT_ROOTS = ("~/Coding", "~/AgentHubProjects")
SKIP = {"node_modules", "build", "dist", "__pycache__", ".venv", "venv"}
REPO_LIMIT = 200
# The whole `scan_roots:` value: its line, and a block list's "- ..." or
# indented lines under it.
_ROOTS_LINE = re.compile(r"^scan_roots:.*(?:\n(?:[ \t]+\S.*|-.*))*", re.MULTILINE)
_roots_lock = threading.Lock()      # Settings' add and remove: read, change, write as one step


def load_roots(path: Path | None = None) -> list[str]:
    """The scan roots as written (with ~). Missing or bad: the defaults."""
    path = path or CONFIG_FILE
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        roots = data.get("scan_roots", list(DEFAULT_ROOTS))
    except (OSError, AttributeError, yaml.YAMLError):
        return list(DEFAULT_ROOTS)
    if not isinstance(roots, list) or not all(isinstance(r, str) and r.strip() for r in roots):
        return list(DEFAULT_ROOTS)
    return [r.strip() for r in roots]


def change_roots(change, path: Path | None = None) -> list[str]:
    """Read the roots, apply `change` (list -> list, may raise ValueError)
    and save the result, with no other change in between. Returns the list."""
    with _roots_lock:
        roots = change(load_roots(path))
        save_roots(roots, path)
        return roots


def save_roots(roots: list[str], path: Path | None = None) -> None:
    """Write the list as one `scan_roots:` line, keeping the rest of the file
    and its comments. A reader never sees half a file (written beside it,
    then swapped in)."""
    path = path or CONFIG_FILE
    line = "scan_roots: " + yaml.safe_dump([str(r) for r in roots], default_flow_style=True,
                                           allow_unicode=True, width=10_000).strip()
    line += "   # folders the discovery drawer looks in (Settings > Workbench)"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if _ROOTS_LINE.search(text):
        text = _ROOTS_LINE.sub(lambda _: line, text, count=1)
    else:
        text = text.rstrip("\n") + ("\n" if text else "") + line + "\n"
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, path)


def check_root(text: str) -> str:
    """A root to add: an existing absolute folder. Returns it as typed (trimmed)."""
    cleaned = text.strip().strip('"').strip()
    folder = Path(cleaned).expanduser()
    if not cleaned or not folder.is_absolute():
        raise ValueError("Give the folder's full path, like D:\\Projects.")
    if not folder.is_dir():
        raise ValueError(f"There is no folder at {folder}.")
    return cleaned


def resolved(root: str) -> Path:
    return Path(root).expanduser().resolve()


def folders(roots: list[str], project_paths: list[str]) -> list[dict]:
    """Folders straight under each root that are not projects (and are not
    hidden, build output or git worktree holders), by name.
    Each: {"name", "path", "root", "slug" (owner/name of a GitHub origin, or None)}."""
    taken = {_key(Path(p)) for p in project_paths}
    found = []
    for root in roots:
        base = resolved(root)
        try:
            children = sorted(base.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            continue
        for child in children:
            name = child.name
            if (name.startswith(".") or name in SKIP or name.endswith(".worktrees")
                    or not child.is_dir() or _key(child) in taken):
                continue
            found.append({"name": name, "path": str(child), "root": root, "slug": origin_slug(child)})
    return found


def _key(path: Path) -> str:
    try:
        return str(path.resolve()).lower()
    except OSError:
        return str(path).lower()


def origin_slug(folder: Path) -> str | None:
    """`owner/name` (lower case) of the folder's GitHub origin, read from
    .git/config without running git; None if it has none."""
    config = configparser.ConfigParser(strict=False, interpolation=None)
    try:
        config.read_string((folder / ".git" / "config").read_text(encoding="utf-8", errors="replace"))
    except (OSError, configparser.Error):
        return None
    url = config.get('remote "origin"', "url", fallback="")
    page = github.web_url(url) if url else None
    return page.removeprefix("https://github.com/").lower() if page else None


def repos(owner: str = "") -> list[dict]:
    """Dan's GitHub repos (or `owner`'s), newest push first, from `gh repo list`.
    Each: {"slug" (owner/name), "url", "pushed_at", "private", "description"}.
    Raises github.GitHubError when gh is missing, signed out or fails."""
    import json
    args = ["repo", "list", *([owner] if owner else []), "--limit", str(REPO_LIMIT),
            "--json", "nameWithOwner,url,pushedAt,isPrivate,description,isArchived"]
    result = github._gh(args, None)
    try:
        rows = json.loads(result.stdout or "[]")
    except ValueError:
        raise github.GitHubError("gh repo list gave an answer the hub could not read.")
    found = [{"slug": r["nameWithOwner"], "url": r["url"], "pushed_at": r.get("pushedAt") or "",
              "private": bool(r.get("isPrivate")), "description": r.get("description") or ""}
             for r in rows if not r.get("isArchived")]
    return sorted(found, key=lambda r: r["pushed_at"], reverse=True)


def unmapped(all_repos: list[dict], known_slugs: set[str]) -> list[dict]:
    """The repos no project or found folder points at."""
    return [r for r in all_repos if r["slug"].lower() not in known_slugs]


def clone(slug: str, root: str) -> Path:
    """Clone a repo into a new folder under `root`. Returns the folder."""
    if not re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", slug):
        raise ValueError("Not a repo name.")
    base = resolved(root)
    if not base.is_dir():
        raise ValueError(f"There is no folder at {base}.")
    target = base / slug.split("/", 1)[1]
    if target.exists():
        raise ValueError(f"{target} already exists.")
    github._gh(["repo", "clone", slug, str(target), "--", "--quiet"], None)
    return target
