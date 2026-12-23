"""Finds the adapters: every Adapter subclass in a module of this package.

Adding a provider is adding a file here; deleting a file removes it.
"""

import copy
import importlib
import pkgutil
from pathlib import Path

import yaml

from app.adapters.base import Adapter


def load_adapters() -> dict[str, Adapter]:
    """One instance of each adapter, keyed by its name."""
    adapters = {}
    for module_info in pkgutil.iter_modules(__path__):
        if module_info.name == "base":
            continue
        module = importlib.import_module(f"{__name__}.{module_info.name}")
        for value in vars(module).values():
            if isinstance(value, type) and issubclass(value, Adapter) and value is not Adapter:
                adapters[value.name] = value()
    return dict(sorted(adapters.items()))


def check_health(adapters: dict[str, Adapter], capabilities_file: Path | None = None) -> dict[str, bool]:
    """Run every adapter's available() check. With capabilities_file, each
    check sees the agent's default `model` (ollama: is it installed?)."""
    health = {}
    for name, adapter in adapters.items():
        if capabilities_file is not None:
            adapter = copy.copy(adapter)
            adapter.model = run_model(name, capabilities_file)
        health[name] = adapter.available()
    return health


def check_logins(adapters: dict[str, Adapter], health: dict[str, bool]) -> dict[str, str]:
    """How to log in, for each agent that is down because it is logged out."""
    notes = {name: adapter.logged_out() for name, adapter in adapters.items() if health.get(name) is False}
    return {name: note for name, note in notes.items() if note}


def _capabilities(agent: str, capabilities_file: Path) -> dict:
    """The agent's entry in capabilities.yaml; {} if missing or unreadable."""
    try:
        data = yaml.safe_load(capabilities_file.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    entry = data.get(agent) if isinstance(data, dict) else None
    return entry if isinstance(entry, dict) else {}


def run_timeout_s(agent: str, capabilities_file: Path) -> float:
    """The agent's `run_timeout_minutes` from capabilities.yaml, in seconds.

    Missing, unreadable or not a positive number: the default (30 minutes).
    """
    minutes = _capabilities(agent, capabilities_file).get("run_timeout_minutes")
    if isinstance(minutes, (int, float)) and not isinstance(minutes, bool) and minutes > 0:
        return float(minutes) * 60
    return Adapter.run_timeout_s


def model_choices(agent: str, capabilities_file: Path) -> list[str]:
    """The agent's `models` list from capabilities.yaml, with its default
    `model` first if the list leaves it out. Empty for an unknown agent."""
    entry = _capabilities(agent, capabilities_file)
    listed = entry.get("models") if isinstance(entry.get("models"), list) else []
    names = [str(name).strip() for name in listed if str(name).strip()]
    default = run_model(agent, capabilities_file)
    if default and default not in names:
        names.insert(0, default)
    return list(dict.fromkeys(names))


def run_model(agent: str, capabilities_file: Path) -> str | None:
    """The agent's `model` from capabilities.yaml, or None for the CLI's default."""
    model = _capabilities(agent, capabilities_file).get("model")
    if isinstance(model, str) and model.strip():
        return model.strip()
    return None
