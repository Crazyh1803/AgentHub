# Agent tools (MCP)

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added, v0.3 step 9)

Lets an agent run the hub's tools itself during its own run, through the
hub's own MCP server. The hub writes config; it never sits between an agent
and a tool (Dan, 2026-11-26: the hub's own server instead of the
third-party blender-mcp / openscad-mcp / comfyui-mcp-server).

- **Server** (`app/mcp_server.py`, `python -m app.mcp_server <folder>
  --agent <name>`): plain JSON-RPC over stdio, no dependency. It offers the
  tools whose `can_drive` names that agent, each with one string argument
  `params` (the same `name=value` lines as a tool run; the tool module's
  docstring is the description). A call runs `Tool.run()` in that project
  folder, so the same checks and outputs apply, and appends an entry to
  `runs/tool-calls.md`. No Run of its own: the agent's run commits what the
  tool made, so still five concepts.
- **Opt-in per project, off by default** (`app/mcp_config.py`): the
  project page's Agent tools panel (`_agent_tools.html`,
  `POST /projects/<id>/agent-tools`) writes or removes the `agent-hub`
  entry in the project's `.mcp.json`, keeping any other servers there. The
  entry's presence is the setting. The same file lets an interactive Claude
  Code session in that folder use the tools. Turning it on also writes an
  agy workspace plugin, `.agents/plugins/agent-hub/` (`plugin.json` +
  `mcp_config.json`, the server with `--agent gemini`); turning it off
  removes it, and `.agents/plugins` and `.agents` if left empty. Each agent
  run with Agent tools on rewrites the plugin (`refresh()`), so projects
  turned on before it existed get it.
- **Hub agent runs**: when the entry is there, `send_task` adds
  `agent_args()` to the run's copy of the adapter: Claude Code gets
  `--mcp-config <entry as JSON> --allowedTools mcp__agent-hub`, Codex gets
  `-c mcp_servers.agent-hub.*` including `default_tools_approval_mode =
  "approve"` (`codex exec` never asks, so it would refuse the call).
  Gemini gets `--settings` allowing `mcp(agent-hub_agent-hub/*)`: agy 1.5
  refuses `mcpServers` in `--settings` and the hub doesn't touch the user's
  global config, so the server comes from the workspace plugin above (agy
  names a plugin's server `<plugin>_<server>`), and headless agy denies any
  MCP call no rule allows. The adapter joins its own `--settings` and this
  one into one (`merge_settings`). Ollama can't use tools.
- **Safety**: only the hub's own tools, which run fixed programs on files
  inside the project (the Blender tool runs only the hub's script, not
  arbitrary Python).
