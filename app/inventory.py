"""Installed tools and disk (G7): what is installed, how big it is, when it
was last used, what depends on it, and whether it is worth its space.

Read-only and no tokens. `scan()` finds the items, `usage()` reads when
things were last used from records the hub already keeps, `judge()` (pure)
gives each item a verdict. The result is cached in data/inventory.json; the
Settings page's Tools & disk tab shows it and offers Remove only for what the
hub installed itself (app/install.py deletes exactly the files it logged).

Items:
  hub     a catalog option the installer put in place (installs.jsonl)
  comfy   a ComfyUI model file put there some other way
  ollama  an Ollama model (`ollama list`)
  recipe  the folder a recipe's program lives in (a venv, say)
  folder  something in tools_root that no install explains

Verdicts: keep (used in the last keep_days, or something depends on it),
superseded (a catalog entry that `replaces` it is installed), orphan (a
file or folder nothing the hub knows explains), unused (nothing depends on
it and not used for keep_days), unknown use (installed outside the hub and
never seen used: the hub can't tell, so it never calls these unused).
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
from contextlib import closing
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from app.procs import NO_WINDOW

KEEP, UNUSED, SUPERSEDED, ORPHAN, UNKNOWN = "keep", "unused", "superseded", "orphan", "unknown use"
CLEANABLE = (UNUSED, SUPERSEDED, ORPHAN)
MODEL_SUFFIXES = {".safetensors", ".ckpt", ".pt", ".pth", ".bin", ".gguf", ".sft", ".onnx"}
HUB_FILES = {"installs.jsonl", "install.lock"}
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__"}
SIDECAR_MAX_BYTES = 512 * 1024
GB = 1024 ** 3
CACHE_VERSION = 2               # bump when Item changes: an older cache is rescanned at once


@dataclass
class Item:
    key: str                    # unique: kind:name
    kind: str                   # hub, comfy, ollama, recipe, folder
    name: str
    paths: list[str] = field(default_factory=list)
    sizes: list[int] = field(default_factory=list)      # each path's size, same order
    size_bytes: int = 0
    hub: bool = False           # installed by the hub: Remove can delete it
    catalog_id: str = ""
    project: str = ""           # the project folder its install ran in ("" if unknown)
    installed_at: str = ""      # ISO time, hub installs
    use_keys: list[str] = field(default_factory=list)   # what usage() records count for it
    token: str = ""             # hub installs: install.confirm_token(), for Remove
    explained: bool = False     # a catalog entry or install accounts for it
    depends: list[str] = field(default_factory=list)
    last_used: str = ""
    verdict: str = ""
    reason: str = ""

    @property
    def size_gb(self) -> float:
        return self.size_bytes / GB


@dataclass
class Sources:
    """What scan() reads; tests pass fakes."""
    log: Path | None = None                  # tools_root/installs.jsonl
    comfy_models: Path | None = None
    tools_root: Path | None = None
    recipes: dict[str, str] = field(default_factory=dict)       # name -> executable
    catalog: dict = field(default_factory=dict)                 # toolfinder.load_catalog()
    ollama_list: Callable[[], list[tuple[str, int]]] = lambda: []
    workflow_dirs: list[Path] = field(default_factory=list)
    type_tools: dict[str, list[str]] = field(default_factory=dict)   # project type -> tools
    ollama_default: str = ""
    tool_sources: dict[str, str] = field(default_factory=dict)   # hub tool -> its source (graphs built in code)


# ---------- scan ----------

def scan(src: Sources) -> list[Item]:
    items = _hub_items(src)
    claimed = {os.path.normcase(p) for item in items for p in item.paths}
    recipes = _recipe_items(src.recipes)
    catalog_files = {Path(str(f.get("to") or "")).name.lower()
                     for options in src.catalog.values() for o in options for f in o.files}
    items += _comfy_items(src.comfy_models, claimed, catalog_files)
    items += _ollama_items(src.ollama_list)
    items += recipes
    items += _folder_items(src.tools_root, {os.path.normcase(p) for r in recipes for p in r.paths})
    _add_depends(items, src)
    return items


def _hub_items(src: Sources) -> list[Item]:
    if src.log is None:
        return []
    from app import install         # the installer's own reading of its log
    info: dict[str, dict] = {}
    for entry in _journal(src.log):
        if entry.get("action") == "install" and entry.get("id"):
            info[str(entry["id"])] = {"time": str(entry.get("time") or ""),
                                      "project": str(entry.get("project") or "")}
    items = []
    for option_id in info:
        try:
            present, token = install.confirm_snapshot(src.log, option_id)   # one read: what is shown is what is confirmed
        except install.InstallError:
            return []
        if not present:
            continue
        sizes = [_size(Path(p)) for p in present]
        items.append(Item(
            key=f"hub:{option_id}", kind="hub", name=option_id, paths=present, sizes=sizes,
            size_bytes=sum(sizes), hub=True, catalog_id=option_id,
            project=info[option_id]["project"], installed_at=info[option_id]["time"],
            use_keys=[f"file:{Path(p).name.lower()}" for p in present], explained=True,
            token=token))
    return items


def _journal(log: Path) -> list[dict]:
    try:
        lines = log.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return []
    entries = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def _comfy_items(models: Path | None, claimed: set[str], catalog_files: set[str]) -> list[Item]:
    items = []
    for path in _walk(models):
        if path.suffix.lower() not in MODEL_SUFFIXES or path.name.startswith("."):
            continue
        if os.path.normcase(str(path)) in claimed:
            continue
        relative = path.relative_to(models).as_posix()
        size = _size(path)
        items.append(Item(key=f"comfy:{relative}", kind="comfy", name=relative, paths=[str(path)],
                          sizes=[size], size_bytes=size, use_keys=[f"file:{path.name.lower()}"],
                          explained=path.name.lower() in catalog_files))
    return items


def _ollama_items(ollama_list) -> list[Item]:
    try:
        models = ollama_list()
    except (OSError, subprocess.SubprocessError, ValueError):
        models = []
    return [Item(key=f"ollama:{name}", kind="ollama", name=name, size_bytes=size,
                 use_keys=[f"ollama:{name}"]) for name, size in models]


def _recipe_items(recipes: dict[str, str]) -> list[Item]:
    folders: dict[str, list[str]] = {}
    for name, executable in recipes.items():
        folder = _program_folder(executable)
        if folder is not None:
            folders.setdefault(str(folder), []).append(name)
    sized = {folder: _folder_size(Path(folder)) for folder in folders}
    return [Item(key=f"recipe:{folder}", kind="recipe", name=Path(folder).name, paths=[folder],
                 sizes=[sized[folder]], size_bytes=sized[folder], use_keys=[f"tool:{n}" for n in names],
                 explained=True, depends=[f"recipe {n}" for n in sorted(names)])
            for folder, names in folders.items()]


def _program_folder(executable: str) -> Path | None:
    """The folder a recipe's program lives in: a venv's root for its python,
    else the program's folder. None for a bare name on PATH."""
    path = Path(os.path.expanduser(executable))
    if not path.is_absolute() or not path.exists():
        return None
    folder = path.parent
    if folder.name.lower() in ("scripts", "bin") and (folder.parent / "pyvenv.cfg").exists():
        folder = folder.parent
    if folder.parent == folder:         # never a drive root
        return None
    return folder


def _folder_items(root: Path | None, listed: set[str]) -> list[Item]:
    """What is in tools_root besides the hub's own files and recipe folders."""
    if root is None or not root.is_dir():
        return []
    items = []
    for child in sorted(root.iterdir()):
        if child.name in HUB_FILES or child.name.startswith(".") or os.path.normcase(str(child)) in listed:
            continue
        size = _folder_size(child) if child.is_dir() else _size(child)
        items.append(Item(key=f"folder:{child.name}", kind="folder", name=child.name,
                          paths=[str(child)], sizes=[size], size_bytes=size))
    return items


def _add_depends(items: list[Item], src: Sources) -> None:
    workflows = _workflow_texts(src.workflow_dirs)
    for item in items:
        names = {Path(p).name.lower() for p in item.paths} if item.kind in ("hub", "comfy") else set()
        for stem, text in workflows:
            label = f"workflow {stem}"
            if label not in item.depends and any(name in text for name in names):
                item.depends.append(label)
        for tool, text in sorted(src.tool_sources.items()):
            if any(name in text.lower() for name in names):
                item.depends.append(f"tool {tool}")
        if item.kind == "recipe":
            recipes = {d.removeprefix("recipe ") for d in item.depends}
            for type_name, tool_names in sorted(src.type_tools.items()):
                if recipes & set(tool_names):
                    item.depends.append(f"project type {type_name}")
        if item.kind == "ollama" and src.ollama_default and item.name == src.ollama_default:
            item.depends.append("the hub's Ollama model (capabilities.yaml)")


def _workflow_texts(folders: list[Path]) -> list[tuple[str, str]]:
    """(name, text) of every workflow file; two folders may share a name."""
    texts = []
    for folder in folders:
        try:
            files = sorted(Path(folder).glob("*.json"))
        except OSError:
            continue
        for file in files:
            try:
                texts.append((file.stem, file.read_text(encoding="utf-8").lower()))
            except (OSError, UnicodeDecodeError):
                continue
    return texts


def _walk(root: Path | None):
    if root is None or not root.is_dir():
        return
    stack = [root]
    while stack:
        try:
            entries = list(os.scandir(stack.pop()))
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    stack.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False):
                    yield Path(entry.path)
            except OSError:
                continue


def _size(path: Path) -> int:
    try:
        return os.lstat(path).st_size
    except OSError:
        return 0


def _folder_size(folder: Path) -> int:
    return sum(_size(path) for path in _walk(folder))


def ollama_list(timeout: float = 15) -> list[tuple[str, int]]:
    """`ollama list` as (name, bytes); none if Ollama isn't there."""
    try:
        out = subprocess.run(["ollama", "list"], capture_output=True, text=True, timeout=timeout,
                             check=False, creationflags=NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return parse_ollama_list(out)


def parse_ollama_list(text: str) -> list[tuple[str, int]]:
    models = []
    for line in text.splitlines()[1:]:
        match = re.match(r"(\S+)\s+\S+\s+([\d.]+)\s*(B|KB|MB|GB|TB)\b", line.strip())
        if match:
            unit = {"B": 1, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}[match.group(3)]
            models.append((match.group(1), int(float(match.group(2)) * unit)))
    return models


# ---------- usage ----------

CALL = re.compile(r"^## (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) UTC: ([\w.-]+), exit code", re.M)


def usage(db_path: Path | None, projects: list[Path], ollama_default: str = "") -> dict[str, str]:
    """use key -> the latest ISO time it was used: tool runs and Ollama runs
    in the hub's database, agents' tool calls (runs/tool-calls.md), and the
    model files named in ComfyUI sidecars."""
    uses: dict[str, str] = {}

    def seen(key: str, when: str) -> None:
        if when and when > uses.get(key, ""):
            uses[key] = when

    if db_path is not None and db_path.exists():
        try:
            with closing(sqlite3.connect(db_path)) as conn:
                rows = conn.execute("SELECT agent, model, MAX(COALESCE(finished_at, started_at)) "
                                    "FROM runs GROUP BY agent, model").fetchall()
        except sqlite3.Error:
            rows = []
        for agent, model, when in rows:
            when = _iso(when)
            seen(f"tool:{agent}", when)
            if agent == "ollama":
                seen(f"ollama:{model or ollama_default}", when)
    for project in projects:
        try:
            text = (project / "runs" / "tool-calls.md").read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            text = ""
        for when, name in CALL.findall(text):
            seen(f"tool:{name}", _iso(when.replace(" ", "T") + "+00:00"))
        for model, when in _sidecar_models(project):
            seen(f"file:{model}", when)
    return uses


def _sidecar_models(project: Path):
    """(model file name, time) from ComfyUI sidecars in a project."""
    for path in _walk_project(project):
        if path.suffix != ".json":
            continue
        try:
            st = path.stat()
            if st.st_size > SIDECAR_MAX_BYTES:
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        if not isinstance(data, dict) or "model" not in data or not ("prompt_id" in data or "workflow" in data):
            continue
        models = data["model"] if isinstance(data["model"], list) else [data["model"]]
        when = datetime.fromtimestamp(st.st_mtime, timezone.utc).isoformat()
        for model in models:
            if isinstance(model, str) and model:
                yield Path(model.replace("\\", "/")).name.lower(), when


def _walk_project(project: Path):
    stack = [project]
    while stack:
        try:
            entries = list(os.scandir(stack.pop()))
        except OSError:
            continue
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    if entry.name not in SKIP_DIRS and not entry.name.endswith(".worktrees"):
                        stack.append(Path(entry.path))
                elif entry.is_file(follow_symlinks=False):
                    yield Path(entry.path)
            except OSError:
                continue


def _iso(value) -> str:
    """A stored time as an aware ISO string ("" if it can't be read)."""
    try:
        when = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return ""
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.astimezone(timezone.utc).isoformat()


# ---------- verdicts ----------

def judge(items: list[Item], uses: dict[str, str], installed_ids: set[str], catalog: dict,
          now: datetime, keep_days: int) -> None:
    """Fill in last_used, verdict and reason (pure)."""
    since = now - timedelta(days=keep_days)
    replaced_by = {old: o.id for options in catalog.values() for o in options
                   for old in getattr(o, "replaces", []) if o.id in installed_ids}
    for item in items:
        item.last_used = max((uses.get(key, "") for key in item.use_keys), default="")
        used = _when(item.last_used)
        installed = _when(item.installed_at)
        if item.depends:
            item.verdict, item.reason = KEEP, "used by " + ", ".join(item.depends)
        elif used and used >= since:
            item.verdict, item.reason = KEEP, f"used {used:%Y-%m-%d}"
        elif item.catalog_id in replaced_by:
            item.verdict, item.reason = SUPERSEDED, f"{replaced_by[item.catalog_id]} replaces it and is installed"
        elif item.hub and installed and installed >= since and not used:
            item.verdict, item.reason = KEEP, f"installed {installed:%Y-%m-%d}"
        elif item.kind == "folder" or (item.kind == "comfy" and not item.explained and not used):
            item.verdict, item.reason = ORPHAN, (
                "nothing the hub knows uses it" + (" (ComfyUI's own window may)" if item.kind == "comfy" else ""))
        elif used or item.hub:
            item.verdict = UNUSED
            item.reason = (f"last used {used:%Y-%m-%d}" if used else "not used since it was installed")
        else:
            item.verdict, item.reason = UNKNOWN, "installed outside the hub, never seen used"


def when(value: str) -> datetime | None:
    """A stored time, timezone-aware (naive ones are UTC); None if unreadable."""
    return datetime.fromisoformat(_iso(value)) if _iso(value) else None


_when = when


def freeable_gb(items: list[Item], on: Path | None = None) -> float:
    """What removing the unused, superseded and orphan items would free; with
    `on`, only those on that folder's disk. A path inside another counted
    one is counted once."""
    device = _device(on) if on is not None else None
    if on is not None and device is None:
        return 0.0
    pairs = [(os.path.normcase(os.path.abspath(path)), path, size) for item in items
             if item.verdict in CLEANABLE for path, size in zip(item.paths, item.sizes)]
    counted: list[str] = []
    total = 0
    for key, path, size in sorted(pairs, key=lambda pair: len(pair[0])):    # folders before what is in them
        if on is not None and _device(Path(path)) != device:
            continue
        if any(key == c or key.startswith(c.rstrip(os.sep) + os.sep) for c in counted):
            continue
        counted.append(key)
        total += size
    return total / GB


def _device(path: Path) -> int | None:
    while not path.exists() and path.parent != path:
        path = path.parent
    try:
        return os.stat(path).st_dev
    except OSError:
        return None


# ---------- settings and cache ----------

@dataclass
class Settings:
    keep_days: int = 30
    scan_hours: float = 24


def load_settings(path: Path) -> Settings:
    """`inventory:` in config/settings.yaml; defaults when missing or bad."""
    import yaml
    from app.settings import read_config
    try:
        raw = read_config(path).get("inventory") or {}
    except (OSError, UnicodeDecodeError, yaml.YAMLError, AttributeError):
        raw = {}
    raw = raw if isinstance(raw, dict) else {}
    out = Settings()
    for key, low in (("keep_days", 1), ("scan_hours", 1)):
        value = raw.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= low:
            setattr(out, key, type(getattr(out, key))(value))
    return out


def save(path: Path, items: list[Item], when: datetime) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"version": CACHE_VERSION, "scanned_at": when.isoformat(), "items": [asdict(item) for item in items]}
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(temp, path)


def load(path: Path) -> tuple[str, list[Item]]:
    """(scan time, items); ("", []) if there is no readable cache, or one
    an older hub wrote (then it is stale, and rescanned)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("version") != CACHE_VERSION:
            return "", []
        items = [Item(**item) for item in data["items"]]
        return str(data["scanned_at"]), items
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError):
        return "", []


def stale(scanned_at: str, now: datetime, hours: float) -> bool:
    when = _when(scanned_at)
    return when is None or now - when >= timedelta(hours=hours)
