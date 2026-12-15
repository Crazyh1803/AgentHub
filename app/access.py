"""Extra access for a project's agent runs: folders outside the project the
agent may use, and commands it may run without asking (config/access.yaml).

A headless agent can't ask for permission, so anything it would ask about is
refused: reading a folder outside the project, or running a command such as
python or ffmpeg. This module turns a project's entry into flags for one run:
  claude_code  --add-dir <folder> ... and the commands as Bash(<cmd>:*) rules
               in --allowedTools (merged with any --allowedTools already there)
  codex        --add-dir <folder> ... (it already runs commands without asking)
  opencode     OpenCode permission rules after the hub's deny rules
               (config/opencode/opencode.jsonc): external_directory allow
               <folder>/*, shell allow "<cmd> *"; carried as one
               --hub-permissions <json> pair the adapter turns into config
Other agents get nothing: agy already allows commands, Ollama runs none.

`full_access: true` lifts the limits instead (Dan, 2026-12-13): Claude Code
runs with --permission-mode bypassPermissions, Codex with --sandbox
danger-full-access, agy without --sandbox, OpenCode with every hub deny rule
undone except `git push`. The run can then do anything Dan can on this
laptop (run any program, install tools, write .git).
Missing folders are skipped. Deleting this module and its two calls in
main.py leaves runs as they were.
"""

import json
from dataclasses import dataclass
from pathlib import Path

import yaml

from app.settings import ROOT

CONFIG_FILE = ROOT / "config" / "access.yaml"


@dataclass(frozen=True)
class Access:
    folders: tuple[Path, ...] = ()
    commands: tuple[str, ...] = ()
    full: bool = False


def for_project(name: str, path: Path | None = None, project_folder: Path | None = None) -> Access:
    """The project's entry, keyed by its name; empty if none or no file.
    Full access also needs the entry's `project_folder` to be the project's
    own folder, so another project given the same name doesn't inherit it."""
    path = path or CONFIG_FILE
    if not path.is_file():
        return Access()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    entry = (data.get("projects") or {}).get(name) or {}
    folders = tuple(Path(str(f)).expanduser() for f in entry.get("folders") or [])
    commands = tuple(str(c).strip() for c in entry.get("commands") or [] if str(c).strip())
    return Access(folders, commands, entry.get("full_access") is True
                  and _same_folder(entry.get("project_folder"), project_folder))


def _same_folder(configured, actual: Path | None) -> bool:
    if not configured or actual is None:
        return False
    try:
        return Path(str(configured)).expanduser().resolve() == Path(actual).expanduser().resolve()
    except OSError:
        return False


def extend(agent: str, args: list[str], access: Access) -> list[str]:
    """args with the flags that grant `access` to this agent's run."""
    if access.full:
        args = full_access(agent, args)
    folders = [f.as_posix() for f in access.folders if f.is_dir()]
    if agent == "claude_code":
        added = [part for folder in folders for part in ("--add-dir", folder)]
        rules = [f"Bash({command}:*)" for command in access.commands]
        return merge_allowed_tools([*args, *added], rules)
    if agent == "codex":
        return [*args, *[part for folder in folders for part in ("--add-dir", folder)]]
    if agent == "opencode":
        # OpenCode matches canonical absolute paths: resolve relative ones and junctions.
        resolved = [f.resolve().as_posix() for f in access.folders if f.is_dir()]
        rules = opencode_rules(resolved, access.commands, access.full)
        return [*args, OPENCODE_RULES_FLAG, json.dumps(rules)] if rules else args
    return args


# The same marker as RULES_FLAG in app/adapters/opencode.py, which takes it
# out of the command line again. Kept as a string so neither module imports
# the other.
OPENCODE_RULES_FLAG = "--hub-permissions"


OPENCODE_CONFIG = ROOT / "config" / "opencode" / "opencode.jsonc"
# Kept under full access too, and used when the file can't be read.
PUSH_DENIES = [{"action": "shell", "resource": pattern, "effect": "deny"}
               for pattern in ("git push *", "git * push *")]


def opencode_rules(folders: list[str], commands: tuple[str, ...], full: bool,
                   config: Path | None = None) -> list[dict]:
    """OpenCode permission rules granting the folders and commands. They load
    after the hub's deny rules, and the last matching rule wins, so the hub's
    shell denies follow the grants again: a `git` grant can't reopen
    `git reset --hard` or `git push`. Full access allows everything the deny
    rules block, then denies only `git push` again."""
    rules = [_rule("external_directory", f"{folder.rstrip('/')}/*") for folder in folders]
    rules += [_rule("shell", f"{command} *") for command in commands]
    if full:
        rules += [_rule(action, "*") for action in ("external_directory", "webfetch", "websearch", "shell")]
        return [*rules, *PUSH_DENIES]
    return [*rules, *hub_shell_denies(config or OPENCODE_CONFIG)] if rules else []


def hub_shell_denies(path: Path) -> list[dict]:
    """The `shell` deny rules in the hub's OpenCode config (JSONC with
    comments on their own lines); PUSH_DENIES if it can't be read."""
    try:
        text = path.read_text(encoding="utf-8")
        data = json.loads("\n".join(line for line in text.splitlines()
                                    if not line.strip().startswith("//")))
    except (OSError, ValueError):
        return list(PUSH_DENIES)
    rules = data.get("permissions") if isinstance(data, dict) else None
    denies = [rule for rule in rules or [] if isinstance(rule, dict)
              and rule.get("action") == "shell" and rule.get("effect") == "deny"]
    return denies or list(PUSH_DENIES)


def _rule(action: str, resource: str) -> dict:
    return {"action": action, "resource": resource, "effect": "allow"}


def full_access(agent: str, args: list[str]) -> list[str]:
    """args with the agent's own limits lifted: no permission prompts to
    refuse, no sandbox."""
    if agent == "claude_code":
        return _set_flag(args, "--permission-mode", "bypassPermissions")
    if agent == "codex":
        return _set_flag(args, "--sandbox", "danger-full-access")
    if agent == "gemini":
        return [a for a in args if a != "--sandbox"]
    return args


def _set_flag(args: list[str], flag: str, value: str) -> list[str]:
    """args with `flag`'s value replaced, or the pair added after the first
    argument (the subcommand or -p) if the flag isn't there."""
    if flag in args and args.index(flag) + 1 < len(args):
        index = args.index(flag)
        return [*args[:index + 1], value, *args[index + 2:]]
    return [*args[:1], flag, value, *args[1:]]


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
