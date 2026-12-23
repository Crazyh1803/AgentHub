"""Codex CLI adapter: `codex exec`, brief on stdin.

The answer comes as JSON events (RV6). The run keeps the last message as its
output, as plain `codex exec` prints it, the token counts, and a short log of
what Codex did. Codex keeps the full transcript itself, under the session id.
"""

import json
import re
from pathlib import Path

from app.adapters.base import Adapter, RunResult, run_command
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
    output_args = ["--json"]
    # No read_only_args: --sandbox read-only still loads the MCP servers in
    # ~/.codex/config.toml (and `-c mcp_servers={}` doesn't remove them), so
    # Codex never writes a plan summary (R5).
    # The trailing "-" tells `codex exec` to read the prompt from stdin; it
    # comes after any --model flag.
    stdin_args = ["-"]
    # Exits non-zero when nobody is logged in (then every run would fail).
    check_args = ["login", "status"]

    def logged_out(self) -> str:
        """`codex login status` says "Not logged in" when nobody is."""
        answer = run_command(self.name, self.executable, self.check_args, Path.home(), self.check_timeout_s)
        if answer.exit_code != 0 and "not logged in" in f"{answer.stdout}\n{answer.stderr}".lower():
            return "Codex is logged out. To log in, run codex login in a terminal."
        return ""

    extra_rule = NO_BROWSER
    output_rules = "\n".join([OUTPUT_RULES, NO_BROWSER_RULE])

    def run(self, brief: str, workdir: Path) -> RunResult:
        return read_events(super().run(brief, workdir))


MAX_LOG = 30_000        # characters of log kept: its end, where a failure shows
# How Codex starts every command on Windows: the same on each line of a log.
SHELL = re.compile(r'^"?[^"]*\\(?:powershell|pwsh)\.exe"? -Command ', re.IGNORECASE)
FAILED_LINES = 20       # lines of output kept from a command that failed


def read_events(result: RunResult) -> RunResult:
    """Replace the JSON events with the last message, the token counts and a
    log. Output without events is kept as it is, with no counts."""
    log: list[str] = []
    errors: list[str] = []
    running: dict[str, str] = {}        # commands started and not finished
    reply, reply_at, usage = "", None, None
    failed = completed = seen = False
    for line in result.stdout.split("\n"):      # JSON text may hold U+2028, a line end to splitlines()
        try:
            event = json.loads(line)
        except ValueError:
            event = None
        kind = event.get("type") if isinstance(event, dict) else None
        if not isinstance(kind, str) or not kind.startswith(("thread.", "turn.", "item.", "error")):
            log += [line] if line.strip() else []       # not an event: kept for the reader
            continue
        seen = True
        item = event.get("item") if isinstance(event.get("item"), dict) else {}
        if kind == "thread.started":
            log.append(f"Session: {event.get('thread_id')}")
        elif kind == "item.started" and item.get("type") == "command_execution":
            running[str(item.get("id"))] = _command(item)
        elif kind == "item.completed":
            running.pop(str(item.get("id")), None)
            if item.get("type") == "agent_message":
                reply, reply_at = str(item.get("text") or ""), len(log)
                log.append(reply)
            else:
                log += _item_lines(item)
        elif kind == "turn.completed":
            completed = True
            usage = event.get("usage") if isinstance(event.get("usage"), dict) else usage
        elif kind in ("error", "turn.failed"):
            failed |= kind == "turn.failed"
            error = event.get("error") if isinstance(event.get("error"), dict) else event
            if error.get("message") and error["message"] not in errors:     # Codex says it twice
                errors.append(str(error["message"]))
    if not seen:
        return result

    result.stdout = reply
    if reply_at is not None:
        del log[reply_at]       # the last message is the output; the earlier ones stay in the log
    if result.exit_code == 0 and (failed or not completed):
        result.exit_code = 1        # a turn that worked always ends with turn.completed
        errors = errors or ["codex finished without a final reply"]
    read, out = (_count((usage or {}).get(name)) for name in ("input_tokens", "output_tokens"))
    if read is not None and out is not None:
        result.tokens_in, result.tokens_out = read, out     # the cached part and the reasoning are in them
        result.tokens_cached = _count(usage.get("cached_input_tokens"))
    log += [f"$ {command} (still running when Codex stopped)" for command in running.values()]
    text = "\n".join(log)
    if len(text) > MAX_LOG:
        text = f"(the first {len(text) - MAX_LOG} characters of this log were left out)\n{text[-MAX_LOG:]}"
    # The errors last: the out-of-usage check reads the end.
    result.stderr = "\n".join(part for part in (text, result.stderr.rstrip(), *errors) if part)
    return result


def _item_lines(item: dict) -> list[str]:
    """One thing Codex did, for the log. A command's output only if it failed."""
    kind = item.get("type")
    if kind == "command_execution":
        code = item.get("exit_code")
        lines = [f"$ {_command(item)}" + ("" if code == 0 else f" (exit code {code})")]
        if code != 0:
            lines += str(item.get("aggregated_output") or "").rstrip().splitlines()[-FAILED_LINES:]
        return lines
    if kind == "file_change":
        changes = [c for c in item.get("changes") or [] if isinstance(c, dict)]
        return [f"{c.get('kind')}: {c.get('path')}" for c in changes]
    if kind == "mcp_tool_call":
        line = f"Tool: {item.get('server')}.{item.get('tool')}"
        error = item.get("error")
        return [f"{line} -> {error.get('message') if isinstance(error, dict) else error}" if error else line]
    if kind == "web_search":
        return [f"Web search: {item.get('query')}"]
    if kind == "error":
        return [f"Note: {item.get('message')}"]
    return []           # reasoning and to-do lists


def _command(item: dict) -> str:
    return SHELL.sub("", str(item.get("command")))


def _count(value) -> int | None:
    return value if type(value) is int else None
