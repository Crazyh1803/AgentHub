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


def load_tools() -> dict[str, Tool]:
    """One instance of each tool, keyed by its name."""
    tools = {}
    for module_info in pkgutil.iter_modules(__path__):
        if module_info.name == "base":
            continue
        module = importlib.import_module(f"{__name__}.{module_info.name}")
        for value in vars(module).values():
            if isinstance(value, type) and issubclass(value, Tool) and value is not Tool:
                tools[value.name] = value()
    return dict(sorted(tools.items()))


def check_tools(tools: dict[str, Tool]) -> dict[str, bool]:
    """Run every tool's available() check."""
    return {name: tool.available() for name, tool in tools.items()}


def can_drive(name: str, capabilities_file: Path) -> list[str]:
    """Who may run the tool, from its `can_drive` in capabilities.yaml:
    `hub` (the hub itself, no agent) and/or agent names. [] if not set."""
    try:
        data = yaml.safe_load(capabilities_file.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return []
    entry = data.get(name) if isinstance(data, dict) else None
    drivers = entry.get("can_drive") if isinstance(entry, dict) else None
    return [str(item) for item in drivers] if isinstance(drivers, list) else []
