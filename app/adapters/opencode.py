"""Run OpenCode headless with a brief on stdin and JSON events on stdout.

Both CLI calls use the hub's permission config, skip project config and
turn off auto-updates and hosted free models. OpenCode continues after a
denied tool call and can exit 0 with a reply that reports the denial.
A project's access.yaml grants arrive as extra rules (RULES_FLAG below).
"""

import json
from pathlib import Path

from app.adapters import base
from app.adapters.base import Adapter, RunResult
from app.settings import ROOT

CONFIG_FILE = ROOT / "config" / "opencode" / "opencode.jsonc"
# A project's extra permission rules (app/access.py adds them to run_args as
# this marker and a JSON list). OpenCode has no such flag: run() takes them
# out and passes them as OPENCODE_CONFIG_CONTENT, which loads after
# CONFIG_FILE, so they come after its deny rules (the last match wins).
RULES_FLAG = "--hub-permissions"


def _environment(rules: list[dict] | None = None) -> dict[str, str]:
    env = {
        "OPENCODE_CONFIG": str(CONFIG_FILE),
        "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "OPENCODE_DISABLE_FREE_MODELS": "1",
    }
    if rules:
        env["OPENCODE_CONFIG_CONTENT"] = json.dumps({"permissions": rules})
    return env


def split_rules(args: list[str]) -> tuple[list[str], list[dict]]:
    """args without the RULES_FLAG pairs, and the rules they carried, in order."""
    rest, rules, index = [], [], 0
    while index < len(args):
        if args[index] == RULES_FLAG and index + 1 < len(args):
            loaded = json.loads(args[index + 1])
            rules += [rule for rule in loaded if isinstance(rule, dict)] if isinstance(loaded, list) else []
            index += 2
        else:
            rest.append(args[index])
            index += 1
    return rest, rules


class OpenCode(Adapter):
    name = "opencode"
    executable = "opencode"
    run_args = ["run", "--standalone", "--auto", "--format", "json", "--archived"]
    model_flag = "--model"
    read_only_args = None
    check_args = ["models", "--standalone"]
    check_timeout_s = 60
    health_checks_model = True

    @property
    def heavy_job(self) -> str:
        return "qwen" if (self.model or "").startswith("ollama/") else ""

    def available(self) -> bool:
        if not self.model:
            return False
        result = base.run_command(
            self.name, self.executable, self.check_args, ROOT, self.check_timeout_s, env=_environment(),
        )
        return result.exit_code == 0 and any(
            line.strip() == self.model for line in result.stdout.splitlines()
        )

    def run(self, brief: str, workdir: Path) -> RunResult:
        args, rules = split_rules(self.command_args())
        result = base.run_command(
            self.name, self.executable, args, workdir, self.run_timeout_s,
            stdin=brief, env=_environment(rules),
        )
        return read_events(result)


def read_events(result: RunResult) -> RunResult:
    replies: list[str] = []
    notes: list[str] = []
    stopped = failed = False
    tokens_in = tokens_out = None
    for line in result.stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        part = event.get("part")
        if kind == "text" and isinstance(part, dict):
            reply = part.get("text")
            if isinstance(reply, str):
                replies.append(reply)
        elif kind == "step_finish" and isinstance(part, dict):
            stopped |= part.get("reason") == "stop"
            tokens = part.get("tokens")
            if isinstance(tokens, dict):
                cache = tokens.get("cache")
                cache_read = _count(cache.get("read")) if isinstance(cache, dict) else 0
                tokens_in = (tokens_in or 0) + _count(tokens.get("input")) + cache_read
                tokens_out = (tokens_out or 0) + _count(tokens.get("output")) + _count(tokens.get("reasoning"))
        elif kind in ("retry", "error"):
            failed |= kind == "error"
            error = event.get("error")
            message = error.get("message") if isinstance(error, dict) else error
            if not (isinstance(message, str) and message):
                message = "" if kind == "retry" else "opencode reported an error"
            if message:
                notes.append(f"retry: {message}" if kind == "retry" else message)

    result.tokens_in = tokens_in
    result.tokens_out = tokens_out
    if stopped:
        result.stdout = "\n\n".join(replies)
    else:
        notes.append("opencode finished without a final reply")
    if result.exit_code == 0 and (failed or not stopped):
        result.exit_code = 1
    if notes:
        result.stderr = "\n".join(filter(None, [result.stderr.rstrip(), *notes]))
    return result


def _count(value) -> int:
    return value if type(value) is int else 0
