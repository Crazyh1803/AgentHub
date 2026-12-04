"""Extra access for a project's agent runs: folders outside the project the
agent may use, and commands it may run without asking (config/access.yaml).

A headless agent can't ask for permission, so anything it would ask about is
refused: reading a folder outside the project, or running a command such as
python or ffmpeg. This module turns a project's entry into flags for one run:
  claude_code  --add-dir <folder> ... and the commands as Bash(<cmd>:*) rules
               in --allowedTools (merged with any --allowedTools already there)
  codex        --add-dir <folder> ... (it already runs commands without asking)
Other agents get nothing: agy already allows commands, Ollama runs none.
Missing folders are skipped. Deleting this module and its two calls in
main.py leaves runs as they were.
"""

from dataclasses import dataclass
from pathlib import Path

import yaml

from app.settings import ROOT

CONFIG_FILE = ROOT / "config" / "access.yaml"


@dataclass(frozen=True)
class Access:
    folders: tuple[Path, ...] = ()
    commands: tuple[str, ...] = ()


def for_project(name: str, path: Path | None = None) -> Access:
    """The project's entry, keyed by its name; empty if none or no file."""
    path = path or CONFIG_FILE
    if not path.is_file():
        return Access()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    entry = (data.get("projects") or {}).get(name) or {}
    folders = tuple(Path(str(f)).expanduser() for f in entry.get("folders") or [])
    commands = tuple(str(c).strip() for c in entry.get("commands") or [] if str(c).strip())
    return Access(folders, commands)


def extend(agent: str, args: list[str], access: Access) -> list[str]:
    """args with the flags that grant `access` to this agent's run."""
    folders = [f.as_posix() for f in access.folders if f.is_dir()]
    if agent == "claude_code":
        added = [part for folder in folders for part in ("--add-dir", folder)]
        rules = [f"Bash({command}:*)" for command in access.commands]
        return merge_allowed_tools([*args, *added], rules)
    if agent == "codex":
        return [*args, *[part for folder in folders for part in ("--add-dir", folder)]]
    return args


def merge_allowed_tools(args: list[str], extra: list[str]) -> list[str]:
    """Every `--allowedTools <value>` pair, plus `extra`, as one flag at the
    end, each tool its own argument (so a rule's spaces stay inside it)."""
    tools, rest, index = [], [], 0
    while index < len(args):
        if args[index] == "--allowedTools" and index + 1 < len(args):
            tools += [t for t in args[index + 1].split(",") if t]
            index += 2
        else:
            rest.append(args[index])
            index += 1
    tools = list(dict.fromkeys([*tools, *extra]))
    return [*rest, "--allowedTools", *tools] if tools else rest
