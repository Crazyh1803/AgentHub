"""Claude Code adapter: `claude -p`, brief on stdin.

The reply comes as one JSON result (RV6): the run keeps its text, as plain
`-p` would print it, and the token counts.
"""

import json
from pathlib import Path

from app.adapters.base import Adapter, RunResult, run_command


class ClaudeCode(Adapter):
    name = "claude_code"
    executable = "claude"
    # -p prints the reply and exits, reading the prompt from stdin.
    # acceptEdits lets it edit files in the project without asking; shell
    # commands it would need approval for are refused, not run.
    run_args = ["-p", "--permission-mode", "acceptEdits"]
    output_args = ["--output-format", "json"]
    # No built-in tools (--tools ""), no settings files (--restricted), no MCP
    # servers: it can only read the brief and reply.
    read_only_args = ["-p", "--restricted", "--strict-mcp-config", "--permission-mode", "default",
                      "--tools", ""]
    # Exits non-zero when nobody is logged in (then every run would fail).
    check_args = ["auth", "status"]

    def logged_out(self) -> str:
        """`claude auth status` answers in JSON, with loggedIn false when nobody is."""
        answer = run_command(self.name, self.executable, self.check_args, Path.home(), self.check_timeout_s)
        try:
            status = json.loads(answer.stdout)
        except ValueError:
            return ""
        if isinstance(status, dict) and status.get("loggedIn") is False:
            return "Claude is logged out. To log in, run claude auth login in a terminal."
        return ""

    def run(self, brief: str, workdir: Path) -> RunResult:
        return read_result(super().run(brief, workdir))


def read_result(result: RunResult) -> RunResult:
    """Replace the JSON with the reply's text and fill in the token counts.
    Output without a result is kept as it is, with no counts."""
    final = _find(result.stdout)
    if final is None:
        return result
    reply = final.get("result")
    result.stdout = reply if isinstance(reply, str) else ""
    result.tokens_in, result.tokens_out, result.tokens_cached = _usage(final)
    if final.get("is_error"):
        if result.exit_code == 0:
            result.exit_code = 1
        if not result.stdout:       # e.g. it ran out of turns: the JSON says why
            errors = [e for e in final.get("errors") or [] if isinstance(e, str)]
            why = "\n".join(errors) or f"claude stopped: {final.get('subtype') or 'no reason given'}"
            result.stderr = "\n".join(part for part in (result.stderr.rstrip(), why) if part)
    return result


def _find(stdout: str) -> dict | None:
    """The last result object: the whole output, one line of it, or (with
    `verbose` on in the user's settings) the last item of a list."""
    for text in (stdout, *reversed(stdout.split("\n"))):
        try:
            data = json.loads(text)
        except ValueError:
            continue
        for item in reversed(data if isinstance(data, list) else [data]):
            if isinstance(item, dict) and item.get("type") == "result":
                return item
    return None


def _usage(final: dict) -> tuple[int | None, int | None, int | None]:
    """(in, out, cached part of in). modelUsage counts every model the run
    used, subagents too; `usage` is only for a result without it."""
    models = final.get("modelUsage")
    if isinstance(models, dict) and models:
        rows = list(models.values())
        names = ("inputTokens", "cacheCreationInputTokens", "cacheReadInputTokens", "outputTokens")
    else:
        rows = [final.get("usage")]
        names = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
    # One count missing would make the sum too low: then it is unknown.
    if not all(isinstance(row, dict) and type(row.get(name)) is int for row in rows for name in names):
        return None, None, None
    new, written, read, out = (sum(row[name] for row in rows) for name in names)
    return new + written + read, out, read
