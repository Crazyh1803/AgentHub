"""Finds the hub's tools: every Tool subclass in a module of this package (v0.3).

Adding a tool is adding a file here plus an entry in capabilities.yaml;
deleting the file removes it. The hub runs a tool only when its entry says
`can_drive: [hub, ...]` (see ARCHITECTURE.md, "Tool runs").
"""

import importlib
import pkgutil
from pathlib import Path

import yaml

from app.tools.base import Tool

HUB = "hub"


def load_tools(capabilities_file: Path | None = None) -> dict[str, Tool]:
    """One instance of each tool, keyed by its name. A tool's `executable` in
    capabilities.yaml (a full path, for a program that isn't on PATH)
    replaces the name the tool looks up."""
    tools = {}
    for module_info in pkgutil.iter_modules(__path__):
        if module_info.name == "base":
            continue
        module = importlib.import_module(f"{__name__}.{module_info.name}")
        for value in vars(module).values():
            if isinstance(value, type) and issubclass(value, Tool) and value is not Tool:
                tool = value()
                path = _entry(value.name, capabilities_file).get("executable") if capabilities_file else None
                if isinstance(path, str) and path.strip():
                    tool.executable = str(Path(path.strip()).expanduser())
                tools[value.name] = tool
    return dict(sorted(tools.items()))


def check_tools(tools: dict[str, Tool]) -> dict[str, bool]:
    """Run every tool's available() check."""
    return {name: tool.available() for name, tool in tools.items()}


def can_drive(name: str, capabilities_file: Path) -> list[str]:
    """Who may run the tool, from its `can_drive` in capabilities.yaml:
    `hub` (the hub itself, no agent) and/or agent names. [] if not set."""
    drivers = _entry(name, capabilities_file).get("can_drive")
    return [str(item) for item in drivers] if isinstance(drivers, list) else []


def _entry(name: str, capabilities_file: Path) -> dict:
    """The tool's entry in capabilities.yaml; {} if missing or unreadable."""
    try:
        data = yaml.safe_load(capabilities_file.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    entry = data.get(name) if isinstance(data, dict) else None
    return entry if isinstance(entry, dict) else {}
