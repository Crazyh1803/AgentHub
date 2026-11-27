"""The speed/quality setting (v0.4 step 6b): fast, balanced or best.

`config/quality.yaml` maps each position to tool parameters and agent
models, so tools and adapters never know the setting exists: a tool run gets
the position's parameters added (the task's own always win), and an agent
task with no model picked gets the position's model. The header's Quality
list saves `default`; a plan or a task can pick another position.

Deleting this module means removing its calls in main.py.
"""

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from app.settings import ROOT

CONFIG_FILE = ROOT / "config" / "quality.yaml"
POSITIONS = ("fast", "balanced", "best")
DEFAULT = "balanced"


@dataclass
class Position:
    models: dict[str, str] = field(default_factory=dict)               # agent -> model
    tools: dict[str, dict[str, str]] = field(default_factory=dict)     # tool -> {param: value}


@dataclass
class QualityConfig:
    default: str = DEFAULT
    positions: dict[str, Position] = field(default_factory=dict)

    def pick(self, chosen: str | None) -> str:
        """The position to use: `chosen` if it is one, else the default."""
        return chosen if chosen in POSITIONS else self.default

    def tool_params(self, tool: str, text: str, position: str) -> str:
        """The tool run's parameters with the position's added for any name
        the text doesn't set already."""
        extra = self.positions.get(position, Position()).tools.get(tool) or {}
        given = {line.split("=", 1)[0].strip() for line in text.splitlines() if "=" in line}
        added = [f"{name}={value}" for name, value in extra.items() if name not in given]
        if not added:
            return text
        return "\n".join(part for part in (text.rstrip("\n"), *added) if part)

    def model(self, agent: str, position: str) -> str | None:
        return self.positions.get(position, Position()).models.get(agent)


def load(path: Path = CONFIG_FILE) -> QualityConfig:
    """The quality file; defaults for anything missing or malformed."""
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    config = QualityConfig(default=raw.get("default") if raw.get("default") in POSITIONS else DEFAULT)
    positions = raw.get("positions") if isinstance(raw.get("positions"), dict) else {}
    for name in POSITIONS:
        entry = positions.get(name) if isinstance(positions.get(name), dict) else {}
        models = entry.get("models") if isinstance(entry.get("models"), dict) else {}
        tools = entry.get("tools") if isinstance(entry.get("tools"), dict) else {}
        config.positions[name] = Position(
            models={str(k): str(v) for k, v in models.items() if v},
            tools={str(t): {str(k): str(v) for k, v in p.items()} for t, p in tools.items() if isinstance(p, dict)},
        )
    return config


def save_default(position: str, path: Path = CONFIG_FILE) -> None:
    """Change `default` in the quality file, keeping its comments."""
    if position not in POSITIONS:
        raise ValueError(f"Unknown position {position}")
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    text, count = re.subn(r"(?m)^default:[ \t]*\S+", f"default: {position}", text)
    if count == 0:
        text = f"default: {position}\n" + text
    path.write_text(text, encoding="utf-8")
