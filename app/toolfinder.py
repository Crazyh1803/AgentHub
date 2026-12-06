"""Find a tool for what a plan step needs (G2). Reads only; installs nothing.

`config/tool_catalog.yaml` lists, per capability, free options to install
and paid ones (advice only). `resolve()` says, for one capability on this
machine: already installed, a free option that fits, free options that
don't fit (and why), or nothing free. The plan page shows it on a step the
checker marked "needs tool". Installing is G3's job.
"""
from __future__ import annotations

import ctypes
import functools
import json
import math
import os
import re
import shutil
import subprocess
import threading
import dataclasses
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

import yaml

from app.settings import ROOT
from app.procs import NO_WINDOW

CATALOG_FILE = ROOT / "config" / "tool_catalog.yaml"
ACCEPTED_FILE = ROOT / "config" / "tool_catalog_accepted.yaml"
SETTINGS_FILE = ROOT / "config" / "settings.yaml"

INSTALLED = "installed"
FREE_FIT = "free fit"
NO_FIT = "free, doesn't fit"
NONE = "none"


@dataclass
class Option:
    id: str
    what: str
    free: bool
    method: str = ""
    files: list[dict] = field(default_factory=list)
    needs: dict = field(default_factory=dict)
    licence: str = ""
    becomes: str = ""
    checked: bool = False
    not_ready: str = ""         # why the hub can't run it yet, even once installed
    cost: str = ""
    integration: str = ""
    replaces: list[str] = field(default_factory=list)   # older catalog ids this one supersedes (G7)

    @property
    def size_gb(self) -> float:
        """The download, all files together (the `needs.disk_gb` if larger)."""
        files = sum(_number(f.get("size_gb")) or 0 for f in self.files)
        return max(files, _number(self.needs.get("disk_gb")) or 0)


@dataclass
class Machine:
    vram_gb: float | None       # the largest NVIDIA GPU; None when there is none
    ram_gb: float | None
    free_gb: float | None       # free disk where the option would go


@dataclass
class Settings:
    comfyui_models: Path | None = None
    tools_root: Path | None = None
    min_free_gb: float = 30


@dataclass
class AutoRules:
    """`auto_install:` in config/settings.yaml (G3)."""
    enabled: bool = False
    max_gb: float = 10
    per_day_gb: float = 25
    methods: tuple[str, ...] = ("comfy_models",)
    licences: tuple[str, ...] = ("MIT", "Apache-2.0")


@dataclass
class Resolution:
    kind: str                           # INSTALLED, FREE_FIT, NO_FIT or NONE
    option: Option | None = None        # the one to use or install
    why_not: list[str] = field(default_factory=list)    # NO_FIT: one line per free option
    paid: list[Option] = field(default_factory=list)
    missing_workflow: str = ""          # INSTALLED, but the workflow it `becomes` isn't found

    def note(self, capability: str) -> str:
        """One line for the plan page."""
        if self.kind == INSTALLED and self.option.not_ready:
            return (f"{self.option.id}'s model files are in place, but the hub can't run it yet: "
                    f"{self.option.not_ready}")
        if self.kind == INSTALLED and self.missing_workflow:
            return (f"{self.option.id}'s model files are in place, but its workflow "
                    f"{self.missing_workflow} isn't in ComfyUI's workflow folders; add it, "
                    f"then use {self.option.becomes}")
        if self.kind == INSTALLED:
            return f"{self.option.id} is installed for {capability}: use it as {self.option.becomes}"
        if self.kind == FREE_FIT:
            option = self.option
            unchecked = "; its details aren't checked yet" if not option.checked else ""
            return (f"free option: {option.id}, {option.what} ({option.size_gb:g} GB, "
                    f"{option.licence or 'licence unknown'}), not installed{unchecked}")
        text = ("free options don't fit this machine: " + "; ".join(self.why_not)
                if self.kind == NO_FIT else f"no free option for {capability} in config/tool_catalog.yaml")
        if self.paid:
            text += ". Paid: " + "; ".join(f"{p.id} ({p.what}, {p.cost})" for p in self.paid)
        return text


def load_catalog(path: Path = CATALOG_FILE, accepted: Path = ACCEPTED_FILE) -> dict[str, list[Option]]:
    """Load reviewed options first, then append accepted free options by capability."""
    catalog = {}
    seen = set()
    for file, reviewed in ((path, True), (accepted, False)):
        try:
            raw = yaml.safe_load(file.read_text(encoding="utf-8"))
        except (OSError, ValueError, yaml.YAMLError, OverflowError, RecursionError):
            continue
        if not isinstance(raw, dict):
            continue
        for capability, lists in raw.items():
            if not isinstance(lists, dict):
                continue
            name = "_".join(str(capability).lower().split())
            options = []
            kinds = ("free", "paid") if reviewed else ("free",)
            for kind in kinds:
                entries = lists.get(kind)
                for entry in entries if isinstance(entries, list) else []:
                    option = _option(entry, kind == "free")
                    if option and (reviewed or option.id not in seen):
                        options.append(option)
                        seen.add(option.id)
            if reviewed:
                catalog[name] = options
            elif options:
                catalog.setdefault(name, []).extend(options)
    return catalog


def _option(entry, free: bool) -> Option | None:
    if not isinstance(entry, dict) or not entry.get("id"):
        return None
    files = entry.get("files")
    needs = entry.get("needs")
    return Option(
        id=str(entry["id"]), what=str(entry.get("what") or ""), free=free,
        method=str(entry.get("method") or ""),
        files=[f for f in files if isinstance(f, dict)] if isinstance(files, list) else [],
        needs=needs if isinstance(needs, dict) else {},
        licence=str(entry.get("licence") or ""), becomes=str(entry.get("becomes") or ""),
        checked=entry.get("checked") is True, not_ready=str(entry.get("not_ready") or ""),
        cost=str(entry.get("cost") or ""), integration=str(entry.get("integration") or ""),
        replaces=[str(r) for r in entry.get("replaces")] if isinstance(entry.get("replaces"), list) else [],
    )


def load_settings(path: Path = SETTINGS_FILE) -> Settings:
    """`tool_install:` in config/settings.yaml; defaults when missing."""
    try:
        raw = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("tool_install") or {}
    except (OSError, UnicodeDecodeError, yaml.YAMLError, AttributeError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}

    def folder(key):
        value = raw.get(key)
        if not value:
            return None
        path = Path(os.path.expanduser(str(value)))
        return path if path.is_absolute() else ROOT / path     # like the rest of settings.yaml

    reserve = _number(raw.get("min_free_gb"))
    return Settings(folder("comfyui_models"), folder("tools_root"), 30 if reserve is None else reserve)


def load_auto_rules(path: Path = SETTINGS_FILE) -> AutoRules:
    """`auto_install:`; anything missing or bad keeps the safe default."""
    try:
        raw = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("auto_install") or {}
    except (OSError, UnicodeDecodeError, yaml.YAMLError, AttributeError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    rules = AutoRules(enabled=raw.get("enabled") is True)
    for key in ("max_gb", "per_day_gb"):
        if _number(raw.get(key)) is not None:
            setattr(rules, key, _number(raw[key]))
    for key in ("methods", "licences"):
        if isinstance(raw.get(key), list):
            setattr(rules, key, tuple(str(item) for item in raw[key]))
    return rules


def installed_gb_since(log: Path | None, since: datetime) -> float:
    """GB downloaded by installs logged since then (`installs.jsonl`)."""
    total = 0.0
    try:
        lines = log.read_text(encoding="utf-8").splitlines() if log else []
    except (OSError, UnicodeDecodeError):
        return 0.0
    for line in lines:
        try:
            entry = json.loads(line)
            if entry.get("action") == "install" and datetime.fromisoformat(entry["time"]) >= since:
                total += _number(entry.get("new_gb")) or 0
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return total


def auto_reasons(option: Option, rules: AutoRules, settings: Settings,
                 now: datetime | None = None) -> list[str]:
    """Why this free option would not be installed without a click; empty
    when every rule holds (it must also fit the machine: `fits()`)."""
    reasons = []
    if not rules.enabled:
        reasons.append("automatic installs are off (config/settings.yaml auto_install)")
    if not option.checked:
        reasons.append("its catalog entry isn't checked yet")
    if any(not f.get("sha256") for f in option.files):
        reasons.append("not every file has a sha256 in the catalog")
    if option.method not in rules.methods:
        reasons.append(f"{option.method or 'no method'} installs always need a click")
    if option.licence not in rules.licences:
        reasons.append(f"its licence ({option.licence or 'unknown'}) isn't one of {', '.join(rules.licences)}")
    if option.not_ready:
        reasons.append(f"the hub can't run it yet: {option.not_ready}")
    if option.size_gb > rules.max_gb:
        reasons.append(f"{option.size_gb:g} GB, over the {rules.max_gb:g} GB limit")
    now = now or datetime.now(timezone.utc)
    used = installed_gb_since(install_log(settings), now - timedelta(days=1))
    if used + option.size_gb > rules.per_day_gb:
        reasons.append(f"{used:g} GB installed in the last 24 hours; this would pass the "
                       f"{rules.per_day_gb:g} GB a day")
    return reasons


def install_log(settings: Settings) -> Path | None:
    """The installer's journal (G3): in tools_root, else ComfyUI's models
    folder (where comfy_models installs go). The inventory reads the same."""
    root = settings.tools_root or settings.comfyui_models
    return root / "installs.jsonl" if root else None


def target(option: Option, settings: Settings) -> Path | None:
    """The folder the option's files go in."""
    return settings.comfyui_models if option.method == "comfy_models" else settings.tools_root


def installed(option: Option, settings: Settings) -> bool:
    """All of a ComfyUI model's files are in place. Other methods: G3."""
    folder = target(option, settings)
    if option.method != "comfy_models" or folder is None or not option.files:
        return False
    return all(f.get("to") and is_file(folder / str(f["to"])) for f in option.files)


def is_file(path: Path) -> bool:
    """False also when the path can't be read (no permission, bad drive)."""
    try:
        return path.is_file()
    except OSError:
        return False


def fits(option: Option, machine: Machine, min_free_gb: float) -> list[str]:
    """Why the option doesn't fit this machine; empty when it does."""
    reasons = []
    vram = _number(option.needs.get("vram_gb"))
    if vram:
        if machine.vram_gb is None:
            reasons.append(f"needs an NVIDIA GPU with {vram:g} GB, none found")
        elif machine.vram_gb + 0.25 < vram:     # an 8 GB card reports a little under 8
            reasons.append(f"needs {vram:g} GB of GPU memory, this one has {machine.vram_gb:g}")
    ram = _number(option.needs.get("ram_gb"))
    if ram and machine.ram_gb is None:
        reasons.append(f"needs {ram:g} GB of RAM, and this machine's RAM couldn't be read")
    elif ram and machine.ram_gb < ram:
        reasons.append(f"needs {ram:g} GB of RAM, this machine has {machine.ram_gb:g}")
    size = option.size_gb
    if machine.free_gb is None:
        reasons.append("its install folder isn't set (config/settings.yaml tool_install)")
    elif machine.free_gb - size < min_free_gb:
        reasons.append(f"{size:g} GB would leave {machine.free_gb - size:.0f} GB free, "
                       f"under the {min_free_gb:g} GB kept free")
    return reasons


def becomes_of(option: Option) -> tuple[str, str]:
    """(worker, parameters one name=value per line) an installed option
    `becomes`: "comfyui workflow=wan21-t2v" -> ("comfyui", "workflow=wan21-t2v")."""
    words = option.becomes.split()
    if not words:
        return "", ""
    return words[0], "\n".join(word for word in words[1:] if "=" in word)


def paid_advice(capability: str, found: Resolution, declined: bool = False) -> str:
    """Why a step fails with `needs paid service` (G5), the catalog's paid
    options with what each costs and takes, and the one to pick (the first
    listed). Advice only: nothing is signed up for."""
    if declined:
        why = f"you chose to go on without the free option for {capability}"
    elif found.kind == NO_FIT:
        why = "the free options don't fit this machine: " + "; ".join(found.why_not)
    else:
        why = f"there is no free option for {capability} in the tool catalog"
    if not found.paid:
        return (f"needs paid service: {why}. The catalog lists no paid service for {capability} either: "
                "add one to config/tool_catalog.yaml, or give this step to an agent")
    options = "; ".join(f"{p.id} ({p.what}; {p.cost or 'cost not listed'}; "
                        f"takes {p.integration or 'an integration not described yet'})" for p in found.paid)
    return (f"needs paid service: {why}. Paid options: {options}. Recommended: {found.paid[0].id} "
            "(first in the catalog). Nothing was signed up for or keyed in; adding a paid service "
            "is its own build step")


def _still_to_download(option: Option, settings: Settings) -> Option:
    """The option as far as disk goes: when some of its files are already in
    place (shared with another option, G6), it needs room only for the rest."""
    folder = target(option, settings)
    if folder is None or not option.files:
        return option
    have = [f for f in option.files if f.get("to") and is_file(folder / str(f["to"]))]
    if not have:
        return option
    rest = [f for f in option.files if f not in have]
    missing = sum(_number(f.get("size_gb")) or 0 for f in rest)
    disk = _number(option.needs.get("disk_gb"))
    needs = dict(option.needs) | {"disk_gb": min(disk, missing) if disk is not None else missing}
    return dataclasses.replace(option, files=rest, needs=needs)


def workflow_of(option: Option) -> str:
    """The ComfyUI workflow an option `becomes`, or ""."""
    found = re.search(r"\bworkflow=(\S+)", option.becomes)
    return found.group(1) if found else ""


def resolve(capability: str, catalog: dict[str, list[Option]], settings: Settings,
            machine_for: Callable[[Path | None], Machine],
            workflow_found: Callable[[str], bool] = lambda name: True) -> Resolution:
    """What the hub can do about a capability nothing here provides.
    `workflow_found` says whether ComfyUI has a workflow of that name."""
    options = catalog.get(capability, [])
    free = [o for o in options if o.free]
    paid = [o for o in options if not o.free]
    present = [o for o in free if installed(o, settings)]
    missing = {o.id: w for o in present if (w := workflow_of(o)) and not workflow_found(w)}
    ready = [o for o in present if o.id not in missing and not o.not_ready]
    if present:     # one the hub can run beats one that still lacks something
        option = (ready or present)[0]
        return Resolution(INSTALLED, option, missing_workflow=missing.get(option.id, ""), paid=paid)
    why_not = []
    for option in free:
        reasons = fits(_still_to_download(option, settings), machine_for(target(option, settings)),
                       settings.min_free_gb)
        if not reasons:
            return Resolution(FREE_FIT, option, paid=paid)
        why_not.append(f"{option.id}: " + ", ".join(reasons))
    return Resolution(NO_FIT if free else NONE, None, why_not, paid)


# ---------- this machine ----------

def machine(folder: Path | None) -> Machine:
    """This machine, with the free disk where `folder` is (or would be)."""
    return Machine(_vram_gb(), _ram_gb(), _free_gb(folder))


_probe = threading.Lock()     # one nvidia-smi at a time: a second caller waits for the first's answer


def _vram_gb() -> float | None:
    """The largest NVIDIA GPU's memory, read once per hub start."""
    with _probe:
        return _read_vram_gb()


@functools.lru_cache(maxsize=1)
def _read_vram_gb() -> float | None:
    if not shutil.which("nvidia-smi"):
        return None
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=10, check=True, creationflags=NO_WINDOW).stdout
        sizes = [float(line) for line in out.split() if line.replace(".", "", 1).isdigit()]
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    return round(max(sizes) / 1024, 1) if sizes else None


@functools.lru_cache(maxsize=1)
def _ram_gb() -> float | None:
    if os.name == "nt":
        class Status(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong),
                        ("total", ctypes.c_ulonglong), ("free", ctypes.c_ulonglong),
                        ("page_total", ctypes.c_ulonglong), ("page_free", ctypes.c_ulonglong),
                        ("virtual_total", ctypes.c_ulonglong), ("virtual_free", ctypes.c_ulonglong),
                        ("extended", ctypes.c_ulonglong)]
        status = Status()
        status.length = ctypes.sizeof(Status)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
        return round(status.total / 1024 ** 3, 1)
    try:
        return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024 ** 3, 1)
    except (ValueError, OSError, AttributeError):
        return None


def _free_gb(folder: Path | None) -> float | None:
    """Free disk at the folder, or at its nearest existing parent."""
    if folder is None:
        return None
    path = Path(folder)
    while not path.exists() and path != path.parent:
        path = path.parent
    try:
        return round(shutil.disk_usage(path).free / 1024 ** 3, 1)
    except OSError:
        return None


def warm() -> None:
    """Read the GPU and RAM once, off the request path (the hub's start)."""
    _vram_gb()
    _ram_gb()


def _number(value) -> float | None:
    """A finite number, zero or more; None for anything else."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None
