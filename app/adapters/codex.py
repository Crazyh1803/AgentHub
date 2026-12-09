"""Codex CLI adapter: `codex exec`, brief on stdin."""

from app.adapters.base import Adapter
from app.packer import OUTPUT_RULES

# Codex's sandbox can't run a browser: on Windows ("elevated") headless Edge
# crashes there and leaves an "Application Error" box open (Dan, 2026-12-06).
NO_BROWSER = (
    "- Don't start a browser yourself (Edge, Chrome, headless or not): it can't run "
    "inside your sandbox, and its crash leaves a dialog open on Dan's screen.")
# In a task brief, also what to do instead (the planner's prompt gets only the
# line above: it answers with a plan and runs nothing).
NO_BROWSER_RULE = NO_BROWSER + (
    " Check pages with the project's own tests instead (for example Node with a stub "
    "DOM), and say in your report what still needs a look in a real browser.")


class Codex(Adapter):
    name = "codex"
    executable = "codex"
    # workspace-write lets it edit files inside the project folder, sandboxed.
    # (--full-auto meant the same but was removed from codex-cli by 0.166.)
    run_args = ["exec", "--sandbox", "workspace-write"]
    # No read_only_args: --sandbox read-only still loads the MCP servers in
    # ~/.codex/config.toml (and `-c mcp_servers={}` doesn't remove them), so
    # Codex never writes a plan summary (R5).
    # The trailing "-" tells `codex exec` to read the prompt from stdin; it
    # comes after any --model flag.
    stdin_args = ["-"]
    # Exits non-zero when nobody is logged in (then every run would fail).
    check_args = ["login", "status"]
    extra_rule = NO_BROWSER
    output_rules = "\n".join([OUTPUT_RULES, NO_BROWSER_RULE])
