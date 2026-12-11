"""Claude Code adapter: `claude -p`, brief on stdin."""

from app.adapters.base import Adapter


class ClaudeCode(Adapter):
    name = "claude_code"
    executable = "claude"
    # -p prints the reply and exits, reading the prompt from stdin.
    # acceptEdits lets it edit files in the project without asking; shell
    # commands it would need approval for are refused, not run.
    run_args = ["-p", "--permission-mode", "acceptEdits"]
    # No built-in tools (--tools ""), no settings files (--restricted), no MCP
    # servers: it can only read the brief and reply.
    read_only_args = ["-p", "--restricted", "--strict-mcp-config", "--permission-mode", "default",
                      "--tools", ""]
    # Exits non-zero when nobody is logged in (then every run would fail).
    check_args = ["auth", "status"]
