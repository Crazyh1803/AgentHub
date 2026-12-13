"""Finds the hub's tools: every Tool subclass in a module of this package (v0.3),
plus the recipes in config/recipes.yaml (tools defined in config, no code).

Adding a tool is adding a file here plus an entry in capabilities.yaml, or
an entry in recipes.yaml; deleting the file removes it. The hub runs a tool
only when its entry says `can_drive: [hub, ...]` (see ARCHITECTURE.md,
"Tool runs" and "Recipes"). A recipe's `can_drive` and
`run_timeout_minutes` may sit in either file; capabilities.yaml wins.
"""

import importlib
import pkgutil
import re
import sys
from pathlib import Path

import yaml

from app.tools.base import Tool

HUB = "hub"
RECIPES = "recipes.yaml"        # beside capabilities.yaml
DEFAULT_TIMEOUT_S = 1800        # as for agents (app/adapters/base.py)


def load_tools(capabilities_file: Path | None = None) -> dict[str, Tool]:
    """One instance of each tool, keyed by its name, configured from its
    capabilities.yaml entry (Tool.configure: `executable` and any settings
    of the tool's own). With a capabilities file, the recipes beside it too;
    a recipe never replaces a tool written in Python."""
    tools = {}
    for module_info in pkgutil.iter_modules(__path__):
        if module_info.name == "base":
            continue
        module = importlib.import_module(f"{__name__}.{module_info.name}")
        for value in vars(module).values():
            if (isinstance(value, type) and issubclass(value, Tool) and value is not Tool
                    and isinstance(getattr(value, "name", None), str)):
                tool = value()
                if capabilities_file is not None:
                    tool.configure(_entry(value.name, capabilities_file))
                tools[value.name] = tool
    if capabilities_file is not None:
        tools.update(_loaded_recipes(capabilities_file, set(tools)))
    return dict(sorted(tools.items()))


def reload_recipes(tools: dict[str, Tool], capabilities_file: Path) -> dict[str, Tool]:
    """Recheck: a new registry with recipes.yaml read again and the same
    Python tool instances. The caller swaps it in whole, so nothing ever
    sees a half-reloaded one."""
    kept = {name: tool for name, tool in tools.items() if not getattr(tool, "is_recipe", False)}
    return dict(sorted({**kept, **_loaded_recipes(capabilities_file, set(kept))}.items()))


def _loaded_recipes(capabilities_file: Path, taken: set[str]) -> dict[str, Tool]:
    """The recipes beside the capabilities file, each built from its
    recipes.yaml entry with its capabilities.yaml entry on top (_entry(), the
    same merge every other lookup uses); never one named like a tool
    written in Python."""
    names = [name for name in _recipes(capabilities_file)
             if name not in taken and name not in _python_tool_names()]
    return _recipes(capabilities_file, {name: _entry(name, capabilities_file) for name in names})


def check_tools(tools: dict[str, Tool]) -> dict[str, bool]:
    """Run every tool's available() check."""
    return {name: tool.available() for name, tool in tools.items()}


def can_drive(name: str, capabilities_file: Path) -> list[str]:
    """Who may run the tool, from its `can_drive` in capabilities.yaml:
    `hub` (the hub itself, no agent) and/or agent names. [] if not set."""
    drivers = _entry(name, capabilities_file).get("can_drive")
    return [str(item) for item in drivers] if isinstance(drivers, list) else []


def timeout_s(name: str, capabilities_file: Path) -> float:
    """The tool's `run_timeout_minutes`, in seconds; 30 minutes when it is
    missing or not a positive number."""
    minutes = _entry(name, capabilities_file).get("run_timeout_minutes")
    if isinstance(minutes, (int, float)) and not isinstance(minutes, bool) and minutes > 0:
        return float(minutes) * 60
    return DEFAULT_TIMEOUT_S


def tool_guides(tools: dict[str, Tool], names, text: str) -> dict[str, str]:
    """name -> guide for the tools in `names` (the project type's) that the
    task text names as a word (`sculta`, `sculta/part.sculta`) and that have
    a guide (Tool.guide). The packer puts them in the brief."""
    guides = {}
    for name in names or ():
        tool = tools.get(name)
        if tool is None or not re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", text, re.I):
            continue
        guide = tool.guide()
        if guide:
            guides[name] = guide
    return guides


def help_text(tool: Tool) -> str:
    """What a tool does and takes: a recipe's own text, else its module docstring."""
    own = getattr(tool, "help_text", None)
    if callable(own):
        return own()
    return (sys.modules[type(tool).__module__].__doc__ or tool.name).strip()


def _entry(name: str, capabilities_file: Path) -> dict:
    """The tool's settings: its recipes.yaml entry (if any) with its
    capabilities.yaml entry on top. {} if neither has one. A tool written in
    Python never takes settings from recipes.yaml."""
    own = _capabilities(name, capabilities_file)
    if name in _python_tool_names():
        return own
    recipe = _recipe_entry(name, capabilities_file)
    if recipe and not _positive(own.get("run_timeout_minutes")):
        own = {key: value for key, value in own.items() if key != "run_timeout_minutes"}
    return {**recipe, **own}


def _positive(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0


def _capabilities(name: str, capabilities_file: Path) -> dict:
    """The tool's entry in capabilities.yaml; {} if missing or unreadable."""
    return _read_entry(name, capabilities_file)


def _recipe_entry(name: str, capabilities_file: Path) -> dict:
    return _read_entry(name, capabilities_file.parent / RECIPES)


def _python_tool_names() -> set[str]:
    """The names of the tools written in Python (modules are imported once)."""
    names = set()
    for module_info in pkgutil.iter_modules(__path__):
        if module_info.name == "base":
            continue
        module = importlib.import_module(f"{__name__}.{module_info.name}")
        for value in vars(module).values():
            if (isinstance(value, type) and issubclass(value, Tool)
                    and isinstance(getattr(value, "name", None), str)):
                names.add(value.name)
    return names


def _recipes(capabilities_file: Path, entries: dict[str, dict] | None = None) -> dict:
    """The recipes beside the capabilities file (only `entries`' names, built
    from those merged entries, when given). Imported here so that deleting
    recipe.py (and this call) removes recipes and nothing else."""
    from app.tools.recipe import load_recipes
    return load_recipes(capabilities_file.parent / RECIPES, entries)


def _read_entry(name: str, path: Path) -> dict:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    entry = data.get(name) if isinstance(data, dict) else None
    return entry if isinstance(entry, dict) else {}
