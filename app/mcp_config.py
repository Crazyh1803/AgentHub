"""Agent tools (v0.3 step 9): the MCP entries that point agents at the hub's
own MCP server (app/mcp_server.py) for one project.

The hub writes config, it never sits between an agent and a tool. Opt-in
per project and off by default: turning it on writes the `agent-hub` entry
into the project's `.mcp.json` (so an interactive Claude Code session in
that folder finds it too); turning it off removes just that entry. The
entry's presence is the setting, so there is nothing else to store.

For the hub's own agent runs, `agent_args` gives each CLI the same server
on its command line, because a headless CLI won't load a project's MCP
file without asking first:
  claude_code  --mcp-config <the entry as JSON> --allowedTools mcp__agent-hub
  codex        -c mcp_servers.agent-hub.* (TOML overrides, tools approved)
  gemini       --settings allowing mcp(agent-hub_agent-hub/*)
agy 1.5 takes no MCP servers on its command line (--settings refuses
mcpServers) and the hub won't touch the user's global config, so turning
Agent tools on also writes a workspace plugin, .agents/plugins/agent-hub/
(plugin.json + mcp_config.json), which agy loads for runs in the project.
agy names a plugin's server <plugin>_<server>, hence the rule's name.
"""

import json
import shutil
import sys
from pathlib import Path

from app.settings import ROOT

SERVER_NAME = "agent-hub"
CONFIG_FILE = ".mcp.json"
PLUGIN_DIR = Path(".agents") / "plugins" / SERVER_NAME     # agy's workspace plugin
GEMINI_SERVER = f"{SERVER_NAME}_{SERVER_NAME}"             # how agy names the plugin's server


def server_entry(folder: Path, agent: str) -> dict:
    """How to start the hub's MCP server for this project and agent."""
    return {
        "command": Path(sys.executable).as_posix(),
        "args": ["-m", "app.mcp_server", folder.resolve().as_posix(), "--agent", agent],
        "env": {"PYTHONPATH": ROOT.as_posix()},
    }


def is_enabled(folder: Path) -> bool:
    return SERVER_NAME in _servers(_read(folder))


def enable(folder: Path) -> None:
    data = _read(folder)
    data.setdefault("mcpServers", {})[SERVER_NAME] = server_entry(folder, "claude_code")
    _write(folder, data)
    refresh(folder)


def refresh(folder: Path) -> None:
    """(Re)write the agy plugin, so a project that turned Agent tools on
    before the plugin existed, or moved, gets the right one."""
    plugin = folder / PLUGIN_DIR
    plugin.mkdir(parents=True, exist_ok=True)
    _dump(plugin / "plugin.json", {"name": SERVER_NAME,
                                   "description": "The Agent Hub's tools for this project"})
    _dump(plugin / "mcp_config.json", {"mcpServers": {SERVER_NAME: server_entry(folder, "gemini")}})


def disable(folder: Path) -> None:
    """Remove the hub's entry; the file goes too if nothing else is in it."""
    _remove_plugin(folder)
    data = _read(folder)
    servers = _servers(data)
    if SERVER_NAME not in servers:
        return
    del servers[SERVER_NAME]
    if not servers and set(data) == {"mcpServers"}:
        (folder / CONFIG_FILE).unlink()
    else:
        _write(folder, data)


def agent_args(agent: str, folder: Path) -> list[str]:
    """Extra command-line flags that give a headless agent run the hub's
    tools; [] for an agent that can't use MCP (ollama)."""
    entry = server_entry(folder, agent)
    if agent == "claude_code":
        config = json.dumps({"mcpServers": {SERVER_NAME: entry}})
        return ["--mcp-config", config, "--allowedTools", f"mcp__{SERVER_NAME}"]
    if agent == "codex":
        key = f"mcp_servers.{SERVER_NAME}"
        env = ", ".join(f"{name} = {json.dumps(value)}" for name, value in entry["env"].items())
        return ["-c", f"{key}.command={json.dumps(entry['command'])}",
                "-c", f"{key}.args={json.dumps(entry['args'])}",
                "-c", f"{key}.env={{ {env} }}",
                # codex exec never asks, so an unapproved MCP call is refused.
                "-c", f'{key}.default_tools_approval_mode="approve"']
    if agent == "gemini":
        # Headless agy denies MCP calls no rule allows. The adapter merges
        # this --settings with its own.
        return ["--settings", json.dumps({"permissions": {"allow": [f"mcp({GEMINI_SERVER}/*)"]}})]
    return []


def _remove_plugin(folder: Path) -> None:
    """Remove the agy plugin, then .agents/plugins and .agents if empty."""
    plugin = folder / PLUGIN_DIR
    if plugin.is_dir():
        shutil.rmtree(plugin)
    for parent in (plugin.parent, plugin.parent.parent):
        if parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()


def _read(folder: Path) -> dict:
    path = folder / CONFIG_FILE
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ValueError(f"{CONFIG_FILE} in the project is not valid JSON: {exc}") from exc
    return data if isinstance(data, dict) else {}


def _servers(data: dict) -> dict:
    servers = data.get("mcpServers")
    return servers if isinstance(servers, dict) else {}


def _write(folder: Path, data: dict) -> None:
    _dump(folder / CONFIG_FILE, data)


def _dump(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n")
