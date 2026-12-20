"""Gemini adapter: the Antigravity CLI (`agy`), brief on stdin (v0.3).

Google retired the old `gemini` CLI for individual accounts, so this runs
`agy` and signs in with the same Google account (AI Pro). `agy --print` only
takes the prompt as an argument, so the brief goes in as one stream-json
message on stdin instead, and the reply comes back as stream-json events.
The run keeps the final reply as its output and the token counts the CLI
reports.
"""

import json
from pathlib import Path

from app.adapters.base import Adapter, RunResult


class Gemini(Adapter):
    name = "gemini"
    executable = "agy"
    # accept-edits lets it edit files in the project without asking. Headless
    # mode can't ask about terminal commands, so it denies them all unless a
    # rule allows them: command(*) allows them, and --sandbox keeps them from
    # writing outside the project (temp folders excepted), like Codex's
    # workspace-write (Dan, 2026-11-26). It also denies reading files outside
    # the project, which left plans and hub fixes with no reply at all:
    # read_file(*) lets it read anywhere, as Claude and Codex can; writes stay
    # in the project (Dan, 2026-12-17). --settings applies to this run only.
    run_args = [
        "--input-format", "stream-json",
        "--output-format", "stream-json",
        "--mode", "accept-edits",
        "--sandbox",
        "--settings", json.dumps({"permissions": {"allow": ["command(*)", "read_file(*)"]}}),
    ]
    # Lists the models the signed-in account can use; fails when signed out.
    check_args = ["models"]

    def command_args(self) -> list[str]:
        """agy keeps one --settings, so several (this adapter's, Agent
        tools') become one, with their permission rules joined."""
        return merge_settings(super().command_args())

    def run(self, brief: str, workdir: Path) -> RunResult:
        message = json.dumps({"event": "user", "message": {"content": brief}})
        result = super().run(message + "\n", workdir)
        return read_events(result)


def merge_settings(args: list[str]) -> list[str]:
    """Every `--settings <json>` pair as one, where the first was. Lists
    under permissions (allow, deny, ask) are joined; other keys, last wins."""
    merged, rest, first = {}, [], None
    index = 0
    while index < len(args):
        if args[index] == "--settings" and index + 1 < len(args):
            first = len(rest) if first is None else first
            for key, value in json.loads(args[index + 1]).items():
                if key == "permissions" and isinstance(value, dict):
                    rules = merged.setdefault("permissions", {})
                    for kind, items in value.items():
                        rules[kind] = list(dict.fromkeys([*rules.get(kind, []), *items]))
                else:
                    merged[key] = value
            index += 2
        else:
            rest.append(args[index])
            index += 1
    if first is None:
        return args
    return [*rest[:first], "--settings", json.dumps(merged), *rest[first:]]


def read_events(result: RunResult) -> RunResult:
    """Replace the raw event stream with the final reply, its token counts
    and, on failure, the CLI's error. Output with no result event is kept
    as it is, so nothing the CLI wrote is lost, and is a failure."""
    final = None
    for line in result.stdout.split("\n"):      # JSON text may hold U+2028, a line end to splitlines()
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("event") == "result":
            final = event.get("result") or {}
    if final is None:
        # A finished turn always ends with a result event. agy can still exit
        # 0 without one (a permission headless mode can't ask for was
        # denied): the run did nothing, so it failed.
        if result.exit_code == 0:
            result.exit_code = 1
            result.stderr = result.stderr.strip() or "agy finished without a reply"
        return result

    result.stdout = str(final.get("response") or "")
    usage = final.get("usage") or {}
    result.tokens_in = _count(usage.get("input_tokens"))
    result.tokens_out = _count(usage.get("output_tokens"))
    if final.get("status") != "SUCCESS":
        error = str(final.get("error") or f"agy finished with status {final.get('status')}")
        result.stderr = "\n".join(part for part in (result.stderr.rstrip(), error) if part)
        if result.exit_code == 0:
            result.exit_code = 1
    return result


def _count(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None
