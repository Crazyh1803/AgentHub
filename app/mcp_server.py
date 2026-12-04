"""The hub's own MCP server (v0.3 step 9): lets an agent run the hub's tools.

    python -m app.mcp_server <project folder> [--agent NAME]

An agent CLI (Claude Code, Codex, agy) starts this over stdio when a project
has "Agent tools" turned on (app/mcp_config.py writes the entry). It offers
the tools whose `can_drive` in capabilities.yaml names the agent, and runs
them exactly as a hub tool run does, in that one project folder: same
parameters (`name=value` lines), same checks, same outputs. The agent's own
run then commits what the tool made.

Plain JSON-RPC over newline-delimited stdin/stdout, no dependency. Every
call is also written to runs/tool-calls.md in the project.
"""

import argparse
import json
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

import yaml

from app.db import connect
from app.heavy_lock import run_with_lock
from app.projects import load_types
from app.settings import ROOT, load_settings
from app.tools import can_drive, help_text, load_tools
from app.tools.base import Tool

CAPABILITIES_FILE = ROOT / "config" / "capabilities.yaml"
TYPES_DIR = ROOT / "types"
SERVER_NAME = "agent-hub"
PROTOCOL_VERSION = "2025-06-18"
CALL_LOG = "runs/tool-calls.md"


class Server:
    def __init__(self, folder: Path, tools: dict[str, Tool]):
        self.folder = folder
        self.tools = tools

    def handle(self, message: dict) -> dict | None:
        """The reply to one JSON-RPC message; None for a notification."""
        method, msg_id = message.get("method"), message.get("id")
        if msg_id is None:
            return None
        params = message.get("params") or {}
        if method == "initialize":
            result = {
                "protocolVersion": params.get("protocolVersion") or PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": "0.3"},
                "instructions": "Tools the Agent Hub runs for you in this project. "
                                "Each takes `params`: one name=value per line.",
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": [describe(name, tool) for name, tool in self.tools.items()]}
        elif method == "tools/call":
            result = self.call(params.get("name", ""), params.get("arguments") or {})
        else:
            return {"jsonrpc": "2.0", "id": msg_id,
                    "error": {"code": -32601, "message": f"Unknown method {method}"}}
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def call(self, name: str, arguments: dict) -> dict:
        tool = self.tools.get(name)
        if tool is None:
            return _text(f"No tool named {name}: use {', '.join(self.tools) or 'none'}", error=True)
        text = str(arguments.get("params") or "")
        result = run_with_lock(tool, text, self.folder)
        log_call(self.folder, name, text, result.exit_code, result.command)
        body = "\n\n".join(part for part in (
            f"exit code: {result.exit_code}",
            f"command:\n{result.command}" if result.command else "",
            f"output:\n{result.stdout[-8000:]}" if result.stdout.strip() else "",
            f"errors:\n{result.stderr[-4000:]}" if result.stderr.strip() else "",
        ) if part)
        return _text(body, error=result.exit_code != 0)


def describe(name: str, tool: Tool) -> dict:
    """The MCP tool entry: the tool module's docstring says its parameters."""
    doc = help_text(tool)
    return {
        "name": name,
        "description": f"Run {name} in the project (no tokens). {doc}",
        "inputSchema": {
            "type": "object",
            "properties": {"params": {
                "type": "string",
                "description": "One name=value per line, as described above. Empty for the defaults.",
            }},
        },
    }


def tools_for(agent: str, capabilities_file: Path = CAPABILITIES_FILE,
              folder: Path | None = None) -> dict[str, Tool]:
    """The tools this agent may drive, configured as the hub's own. A
    `hub_only` tool (one that runs any code, e.g. blender_script) is never
    offered, whatever capabilities.yaml says. With the project folder, a
    recipe is offered only when the project's type lists it in `tools:`
    (a recipe may run the project's own scripts)."""
    listed = _type_tools(folder) if folder is not None else None
    return {name: tool for name, tool in load_tools(capabilities_file).items()
            if agent in can_drive(name, capabilities_file) and not getattr(tool, "hub_only", False)
            and (listed is None or not getattr(tool, "is_recipe", False) or name in listed)}


def _type_tools(folder: Path) -> set[str]:
    """The `tools:` of the project's type as the hub records it: the type
    from the hub's database (never the project's own, editable files),
    looked up by name among the hub's types. Empty when either is unknown."""
    kind = _project_type(folder)
    try:
        tools = load_types(TYPES_DIR).get(kind or "", {}).get("tools")
    except (OSError, yaml.YAMLError, KeyError, TypeError):
        return set()
    return {str(name) for name in tools} if isinstance(tools, list) else set()


def _project_type(folder: Path) -> str | None:
    """The project's type in the hub's database, matched on its folder."""
    try:
        with closing(connect(load_settings().db_path)) as conn:
            rows = conn.execute("SELECT path, type FROM projects").fetchall()
    except (sqlite3.Error, OSError, KeyError, TypeError, yaml.YAMLError):
        return None
    target = folder.resolve()
    return next((row["type"] for row in rows if Path(row["path"]).resolve() == target), None)


def log_call(folder: Path, name: str, text: str, exit_code: int, command: str) -> None:
    """One entry per call in runs/tool-calls.md, so the run's diff shows it."""
    path = folder / CALL_LOG
    path.parent.mkdir(exist_ok=True)
    when = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    params = text.strip() or "(defaults)"
    entry = (f"## {when}: {name}, exit code {exit_code}\n\n"
             f"Parameters:\n\n```\n{params}\n```\n\nCommands:\n\n```\n{command}\n```\n\n")
    if not path.exists():
        entry = "# Tool calls made by agents (MCP)\n\n" + entry
    with path.open("a", encoding="utf-8", newline="\n") as file:
        file.write(entry)


def _text(text: str, error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": error}


def serve(server: Server, stdin, stdout) -> None:
    for line in stdin:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except ValueError:
            reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            reply = server.handle(message) if isinstance(message, dict) else None
        if reply is not None:
            stdout.write(json.dumps(reply) + "\n")
            stdout.flush()


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("folder", type=Path)
    parser.add_argument("--agent", default="claude_code")
    args = parser.parse_args(argv)
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    serve(Server(args.folder.resolve(), tools_for(args.agent, folder=args.folder.resolve())), sys.stdin, sys.stdout)


if __name__ == "__main__":
    main()
