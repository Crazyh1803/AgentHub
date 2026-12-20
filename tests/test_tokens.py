"""RV6: token counts from Claude Code's and Codex's JSON output. The samples
are what claude 2.1.330 and codex-cli 0.166.0 really print, shortened."""

import copy
import json
import sqlite3
import sys
from datetime import datetime, timezone

import pytest

from app import db, limits, main, tokens
from app.adapters import claude_code, codex, load_adapters
from app.adapters.base import EXIT_NOT_FOUND, EXIT_TIMED_OUT, make_result

CLAUDE = {
    "type": "result", "subtype": "success", "is_error": False, "num_turns": 2, "result": "hello\nDONE",
    "usage": {"input_tokens": 4, "cache_creation_input_tokens": 23756, "cache_read_input_tokens": 70619,
              "output_tokens": 162},
    "modelUsage": {"claude-haiku-5-5": {"inputTokens": 4, "outputTokens": 162, "cacheReadInputTokens": 70619,
                                        "cacheCreationInputTokens": 23756}}}


def command(number, text, output="", code=0):
    return {"type": "item.completed", "item": {"id": f"item_{number}", "type": "command_execution",
                                               "command": text, "aggregated_output": output, "exit_code": code}}


def message(number, text):
    return {"type": "item.completed", "item": {"id": f"item_{number}", "type": "agent_message", "text": text}}


STARTED = {"type": "thread.started", "thread_id": "01a2936a"}
COMPLETED = {"type": "turn.completed", "usage": {"input_tokens": 53685, "cached_input_tokens": 42364,
                                                 "output_tokens": 75, "reasoning_output_tokens": 10}}


def result(stdout, exit_code=0, stderr="", agent="codex"):
    return make_result(agent, datetime.now(timezone.utc), exit_code, stdout, stderr)


def claude(data, exit_code=0, stderr=""):
    text = data if isinstance(data, str) else json.dumps(data)
    return claude_code.read_result(result(text, exit_code, stderr, "claude_code"))


def codex_run(*events, exit_code=0, stderr=""):
    return codex.read_events(result("\n".join(json.dumps(e) for e in events), exit_code, stderr))


def counts(run):
    return run.tokens_in, run.tokens_out, run.tokens_cached


def test_claude_keeps_the_reply_and_the_counts():
    run = claude(CLAUDE)
    assert (run.stdout, run.stderr, run.exit_code) == ("hello\nDONE", "", 0)
    assert counts(run) == (4 + 23756 + 70619, 162, 70619)


def test_claude_counts_every_model_of_the_run():
    data = copy.deepcopy(CLAUDE)
    data["modelUsage"]["claude-opus-5-5"] = {"inputTokens": 10, "outputTokens": 20, "cacheReadInputTokens": 30,
                                             "cacheCreationInputTokens": 40}
    assert counts(claude(data)) == (94379 + 80, 182, 70649)
    del data["modelUsage"]
    assert counts(claude(data)) == (94379, 162, 70619)


@pytest.mark.parametrize("text", [
    json.dumps([{"type": "system"}, CLAUDE]),                   # `verbose` is on in the user's settings
    "a notice\n" + json.dumps(CLAUDE) + "\n"])
def test_claude_result_is_found_among_other_output(text):
    run = claude(text)
    assert run.stdout == "hello\nDONE" and run.tokens_out == 162


def test_claude_never_adds_up_an_incomplete_count():
    data = copy.deepcopy(CLAUDE)
    data["modelUsage"]["claude-opus-5-5"] = {"inputTokens": 10}
    assert counts(claude(data)) == (None, None, None)       # `usage` may leave a model out
    del data["modelUsage"], data["usage"]["output_tokens"]
    assert counts(claude(data)) == (None, None, None)


def test_claude_failure_keeps_its_message_for_the_limit_check():
    run = claude({**CLAUDE, "is_error": True, "result": "You've hit your 5-hour limit"}, exit_code=1)
    assert limits.hit_limit(run.exit_code, run.stdout, run.stderr)
    assert claude({**CLAUDE, "is_error": True}).exit_code == 1
    stopped = {key: value for key, value in CLAUDE.items() if key != "result"}
    run = claude({**stopped, "is_error": True, "subtype": "error_max_turns"}, exit_code=1)
    assert run.stdout == "" and "error_max_turns" in run.stderr


@pytest.mark.parametrize("text", ["plain text", "", "[]", "3", '{"type": "other"}'])
def test_claude_output_without_a_result_is_kept_and_unknown(text):
    run = claude(text)
    assert run.stdout == text and counts(run) == (None, None, None)


def test_claude_result_without_usage_is_unknown_not_zero():
    data = {key: value for key, value in CLAUDE.items() if key not in ("usage", "modelUsage")}
    assert claude(data).stdout == "hello\nDONE" and counts(claude(data)) == (None, None, None)
    assert counts(claude({**data, "usage": {}})) == (None, None, None)


def test_codex_keeps_the_last_message_the_counts_and_a_log():
    run = codex_run(STARTED, message(0, "I'll read it."), command(1, "cat a.txt", "a long file"),
                    command(2, "pytest", "line 1\n1 failed", 1),
                    {"type": "item.completed", "item": {"id": "item_3", "type": "file_change", "changes": [
                        {"path": "a.txt", "kind": "update"}]}},
                    message(4, "hello\nDONE"), COMPLETED)
    assert run.stdout == "hello\nDONE" and run.exit_code == 0
    assert counts(run) == (53685, 75, 42364)
    assert run.stderr.splitlines() == ["Session: 01a2936a", "I'll read it.", "$ cat a.txt",
                                       "$ pytest (exit code 1)", "line 1", "1 failed", "update: a.txt"]


def test_a_line_separator_inside_the_reply_is_not_a_line_end():
    text = "one\u2028two\u0085three"
    raw = "\n".join(json.dumps(e, ensure_ascii=False) for e in (STARTED, message(0, text), COMPLETED))
    assert codex.read_events(result(raw)).stdout == text
    raw = "a notice\n" + json.dumps({**CLAUDE, "result": text}, ensure_ascii=False)
    assert claude(raw).stdout == text


def test_codex_log_leaves_out_the_powershell_start():
    start = '"C:\\\\WINDOWS\\\\v1.0\\\\powershell.exe" -Command '.replace("\\\\", "\\")
    run = codex_run(STARTED, command(0, start + "'ak-lead'"), message(1, "ok"), COMPLETED)
    assert "$ 'ak-lead'" in run.stderr and "powershell" not in run.stderr


def test_codex_failure_ends_the_log_with_the_error_once():
    error = "You've hit your usage limit. usage limit reached"
    run = codex_run(STARTED, {"type": "error", "message": error}, {"type": "turn.failed", "error": {"message": error}})
    assert run.exit_code == 1 and counts(run) == (None, None, None)
    assert run.stderr.endswith(error) and run.stderr.count(error) == 1
    assert limits.hit_limit(run.exit_code, run.stdout, run.stderr)


def test_codex_stopped_halfway_says_what_was_running():
    start = {"type": "item.started", "item": {"id": "item_1", "type": "command_execution", "command": "npm test"}}
    run = codex_run(STARTED, start, exit_code=EXIT_TIMED_OUT, stderr="Timed out after 30 minutes")
    assert "$ npm test (still running" in run.stderr and run.stderr.endswith("Timed out after 30 minutes")


def test_codex_that_ends_early_is_not_done_and_keeps_stray_lines():
    run = codex.read_events(result(json.dumps(STARTED) + "\nwarning: something odd"))
    assert run.exit_code == 1 and run.stdout == ""
    assert "warning: something odd" in run.stderr and run.stderr.endswith("without a final reply")


def test_codex_log_is_cut_at_the_front():
    run = codex_run(*[command(n, f"step {n} " + "x" * 500) for n in range(200)], message(200, "ok"), COMPLETED)
    assert len(run.stderr) < codex.MAX_LOG + 200
    assert run.stderr.startswith("(the first") and "step 199" in run.stderr


@pytest.mark.parametrize("text", ["plain text", "", "3", '{"a": 1}', '{"type": "item.completed", "item": null}\nx'])
def test_codex_output_it_cannot_read_never_breaks_the_run(text):
    assert counts(codex.read_events(result(text))) == (None, None, None)


@pytest.mark.parametrize("agent, events, args", [
    ("claude_code", [CLAUDE], ["--output-format", "json"]), ("codex", [STARTED, message(0, "hello\nDONE"), COMPLETED], ["--json"])])
def test_the_adapter_asks_for_json_and_reads_it(agent, events, args, tmp_path):
    adapter = copy.copy(load_adapters()[agent])
    assert all(arg in adapter.command_args() for arg in args)
    script = f"import sys; sys.stdin.read(); print({chr(10).join(json.dumps(e) for e in events)!r})"
    adapter.executable, adapter.run_args, adapter.stdin_args = sys.executable, ["-c", script], []
    run = adapter.run("hi", tmp_path)
    assert run.stdout == "hello\nDONE" and run.tokens_in > 50_000
    assert adapter.command_args()[2:] == args       # still there when the hub swaps run_args


def test_describe():
    assert tokens.describe("claude_code", 0, 94379, 162, 70619) == "94k in (71k of it cached), 162 out"
    assert tokens.describe("gemini", 0, 1200, 0) == "1k in, 0 out"
    assert tokens.describe("codex", 0, 1200, 5, 0) == "1k in (0 of it cached), 5 out"
    assert tokens.describe("codex", 0, 1200, None).startswith("unknown (")
    for agent, code, why in [("codex", 0, "without them"), ("codex", 1, "failed"), ("codex", EXIT_TIMED_OUT, "time limit"),
                             ("codex", EXIT_NOT_FOUND, "didn't start"), ("ollama", 0, "local model")]:
        text = tokens.describe(agent, code, None, None)
        assert text.startswith("unknown (") and why in text


def test_run_tokens_is_empty_for_tools_and_unfinished_runs():
    run = {"finished_at": "x", "agent": "codex", "exit_code": 0, "tokens_in": None, "tokens_out": None,
           "tokens_cached": None}
    assert main.run_tokens(run).startswith("unknown")
    assert main.run_tokens({**run, "agent": "blender"}) == "" == main.run_tokens({**run, "finished_at": None})


def test_an_older_database_gets_the_column(tmp_path):
    conn = sqlite3.connect(tmp_path / "hub.db")
    conn.row_factory = sqlite3.Row
    conn.executescript(db.SCHEMA.replace("    tokens_cached INTEGER,", ""))
    assert "tokens_cached" not in {row[1] for row in conn.execute("PRAGMA table_info(runs)")}
    db.init_db(conn)
    assert "tokens_cached" in {row[1] for row in conn.execute("PRAGMA table_info(runs)")}
    conn.close()
