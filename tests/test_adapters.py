import json
"""Adapter tests use the Python interpreter as a stand-in CLI, so they need
neither claude nor codex installed and spend no quota."""

import sys
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.adapters import check_health, check_logins, load_adapters, run_timeout_s
from app.adapters import base
from app.adapters.base import EXIT_NOT_FOUND, EXIT_TIMED_OUT, Adapter

ECHO = (
    "import os, sys\n"
    "brief = sys.stdin.read()\n"
    "print(len(brief))\n"
    "print(os.getcwd())\n"
    "print(len(sys.argv))\n"
    "sys.stderr.write('a warning')\n"
    "sys.exit(3)\n"
)


class Fake(Adapter):
    name = "fake"
    executable = sys.executable
    run_args = ["-c", ECHO]


class Missing(Adapter):
    name = "missing"
    executable = "no-such-cli-on-this-machine"
    run_args = []


def test_available_when_version_command_succeeds():
    assert Fake().available() is True


def test_unavailable_when_cli_is_missing():
    assert Missing().available() is False


def test_unavailable_when_version_command_fails():
    broken = Fake()
    broken.check_args = ["-c", "import sys; sys.exit(1)"]
    assert broken.available() is False


def test_run_sends_brief_on_stdin_and_reports_the_outcome(tmp_path):
    brief = "x" * 100_000   # far longer than a Windows command line allows
    result = Fake().run(brief, tmp_path)

    length, cwd, argc = result.stdout.split()
    assert int(length) == 100_000
    assert cwd == str(tmp_path)
    assert int(argc) == 1          # the brief is not among the arguments
    assert result.stderr == "a warning"
    assert result.exit_code == 3
    assert result.agent == "fake"
    assert result.finished_at >= result.started_at
    assert result.duration_s >= 0
    assert (result.run_id, result.task_id, result.tokens_in) == (None, None, None)


def test_run_reports_a_missing_cli_instead_of_raising(tmp_path):
    result = Missing().run("hello", tmp_path)
    assert result.exit_code == EXIT_NOT_FOUND
    assert "not found" in result.stderr


def test_run_command_only_passes_env_when_supplied(monkeypatch, tmp_path):
    show = "import os; print(*(os.environ.get(k, '-') for k in ('HUB_INHERITED', 'HUB_OVERRIDE', 'HUB_CHILD_ONLY')))"
    monkeypatch.setenv("HUB_INHERITED", "inherited")
    monkeypatch.setenv("HUB_OVERRIDE", "parent")
    monkeypatch.delenv("HUB_CHILD_ONLY", raising=False)

    plain = base.run_command("fake", sys.executable, ["-c", show], tmp_path, 30, env=None)
    changed = base.run_command("fake", sys.executable, ["-c", show], tmp_path, 30,
                               env={"HUB_OVERRIDE": "child", "HUB_CHILD_ONLY": "new"})

    assert plain.stdout.split() == ["inherited", "parent", "-"]
    assert changed.stdout.split() == ["inherited", "child", "new"]
    assert base.os.environ["HUB_OVERRIDE"] == "parent"
    assert "HUB_CHILD_ONLY" not in base.os.environ


def test_run_stops_at_the_timeout(tmp_path):
    slow = Fake()
    slow.run_args = ["-c", "import time; time.sleep(30)"]
    slow.run_timeout_s = 1
    result = slow.run("hello", tmp_path)
    assert result.exit_code == EXIT_TIMED_OUT
    assert "Timed out" in result.stderr
    assert result.duration_s < 20


# A child that starts a grandchild sharing its stdout, says the grandchild's
# pid, then (unless told to quit) sleeps too. The grandchild holds the pipe.
TREE = (
    "import subprocess, sys, time\n"
    "kid = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
    "print(kid.pid, flush=True)\n"
    "if sys.argv[1] == 'stay': time.sleep(120)\n"
)


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        import subprocess
        listed = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True,
                                text=True, creationflags=subprocess.CREATE_NO_WINDOW).stdout
        return str(pid) in listed.split()
    try:
        base.os.kill(pid, 0)
    except OSError:
        return False
    try:   # killed but not yet reaped (a zombie) counts as stopped
        with open(f"/proc/{pid}/stat") as stat:
            return stat.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return True


def test_a_timeout_stops_grandchildren_that_hold_the_output_pipe(tmp_path):
    for mode in ("stay", "quit"):   # the child still running, or gone with the pipe held
        begun = time.monotonic()
        result = base.run_command("fake", sys.executable, ["-c", TREE, mode], tmp_path, 2)
        assert result.exit_code == EXIT_TIMED_OUT, mode
        assert time.monotonic() - begun < 15, mode
        assert "Timed out" in result.stderr
        grandchild = int(result.stdout.split()[0])   # output before the stop is kept
        assert not _alive(grandchild), mode


def test_a_child_windows_will_not_put_in_a_job_is_ended_not_run(monkeypatch, tmp_path):
    if sys.platform != "win32":
        return   # off Windows the tree is a process group: nothing to refuse
    from app import procs

    started = []

    def refuse(proc):
        started.append(proc)
        raise OSError("job refused")

    monkeypatch.setattr(procs, "_job_for", refuse)
    result = base.run_command("fake", sys.executable, ["-c", "print('ran')"], tmp_path, 30)
    assert result.exit_code == base.EXIT_NOT_FOUND
    assert "job refused" in result.stderr
    assert result.stdout == ""
    assert started[0].poll() is not None     # the suspended child was ended


def test_a_timed_out_run_keeps_what_the_cli_wrote_before_it_was_stopped(tmp_path):
    slow = Fake()
    slow.run_args = ["-c", (
        "import sys, time\n"
        "print('halfway done', flush=True)\n"
        "sys.stderr.write('working on step 2\\n'); sys.stderr.flush()\n"
        "time.sleep(30)\n"
    )]
    slow.run_timeout_s = 3
    result = slow.run("hello", tmp_path)
    assert result.exit_code == EXIT_TIMED_OUT
    assert "halfway done" in result.stdout
    assert result.stderr.startswith("working on step 2")
    assert "Timed out after 0.05 minutes" in result.stderr


def test_run_timeout_comes_from_capabilities_with_a_default(tmp_path):
    capabilities = tmp_path / "capabilities.yaml"
    capabilities.write_text(
        "codex:\n  run_timeout_minutes: 90\n"
        "claude_code:\n  run_timeout_minutes: nonsense\n"
        "other:\n  run_timeout_minutes: 0\n",
        encoding="utf-8",
    )
    assert run_timeout_s("codex", capabilities) == 5400
    assert run_timeout_s("claude_code", capabilities) == 1800
    assert run_timeout_s("other", capabilities) == 1800
    assert run_timeout_s("unknown", capabilities) == 1800
    assert run_timeout_s("codex", tmp_path / "missing.yaml") == 1800


def test_load_adapters_finds_every_provider():
    adapters = load_adapters()
    assert list(adapters) == ["claude_code", "codex", "gemini", "ollama", "opencode"]
    assert adapters["claude_code"].executable == "claude"
    assert adapters["claude_code"].run_args[0] == "-p"
    assert adapters["codex"].run_args[0] == "exec"


def test_check_health_reports_each_adapter():
    assert check_health({"fake": Fake(), "missing": Missing()}) == {"fake": True, "missing": False}


@pytest.mark.parametrize("printed, logged_out", [
    ('{"loggedIn": false}', True), ('{"loggedIn": true}', False), ("[]", False), ("a crash", False),
])
def test_claude_says_how_to_log_in_only_when_logged_out(printed, logged_out):
    claude = load_adapters()["claude_code"]
    claude.executable = sys.executable
    claude.check_args = ["-c", f"import sys; print({printed!r}); sys.exit(1)"]
    assert ("claude auth login" in claude.logged_out()) is logged_out
    assert bool(check_logins({"claude_code": claude}, {"claude_code": False})) is logged_out


def test_codex_says_how_to_log_in_only_when_logged_out():
    codex = load_adapters()["codex"]
    codex.executable = sys.executable
    codex.check_args = ["-c", "import sys; sys.exit('Not logged in')"]
    assert "codex login" in codex.logged_out()
    codex.check_args = ["-c", "import sys; sys.exit('no network')"]
    assert codex.logged_out() == ""


def test_check_logins_asks_only_agents_that_are_down():
    def asked():
        raise AssertionError("an agent that is up was asked")
    up = SimpleNamespace(logged_out=asked)
    assert check_logins({"up": up, "missing": Missing()}, {"up": True, "missing": False}) == {}


def test_the_model_flag_goes_before_the_stdin_marker():
    codex = load_adapters()["codex"]
    assert codex.command_args() == ["exec", "--sandbox", "workspace-write", "--json", "-"]
    codex.model = "some-model"
    assert codex.command_args() == ["exec", "--sandbox", "workspace-write", "--json", "--model", "some-model", "-"]


def test_claude_gets_the_model_when_one_is_set():
    claude = load_adapters()["claude_code"]
    claude.model = "sonnet"
    assert claude.command_args()[-2:] == ["--model", "sonnet"]


def test_run_model_reads_capabilities(tmp_path):
    from app.adapters import run_model

    caps = tmp_path / "capabilities.yaml"
    caps.write_text("claude_code:\n  model: opus\ncodex:\n  model:\n", encoding="utf-8")
    assert run_model("claude_code", caps) == "opus"
    assert run_model("codex", caps) is None
    assert run_model("other", caps) is None
    assert run_model("codex", tmp_path / "missing.yaml") is None


def test_model_choices_put_the_default_first_when_missing(tmp_path):
    from app.adapters import model_choices

    caps = tmp_path / "capabilities.yaml"
    caps.write_text("claude_code:\n  model: fable\n  models: [opus, opus, sonnet]\n", encoding="utf-8")
    assert model_choices("claude_code", caps) == ["fable", "opus", "sonnet"]
    assert model_choices("codex", caps) == []


def test_health_checks_use_each_clis_login_status():
    adapters = load_adapters()
    assert adapters["claude_code"].check_args == ["auth", "status"]
    assert adapters["codex"].check_args == ["login", "status"]


def test_ollama_takes_the_model_as_an_argument_and_cleans_its_spinner(monkeypatch, tmp_path):
    from app.adapters import ollama

    adapter = ollama.Ollama()
    adapter.model = "qwen:7b"
    assert adapter.command_args() == ["run", "qwen:7b", "--nowordwrap", "--hidethinking", "--think=false"]
    noise = "\x1b[?25l\x1b[1G⠋ \x1b[K\x1b[?25h\r\x1b[2K\x1b[1G\nError: model 'qwen:7b' not found\n"
    assert ollama.clean(noise) == "Error: model 'qwen:7b' not found"


OLLAMA_LIST = ("NAME                     ID              SIZE      MODIFIED\n"
               "qwen3.5:9b-16k           56671c2ab938    6.6 GB    3 hours ago\n"
               "gemma4:latest            6114515d63c1    8.0 GB    3 weeks ago\n")


def test_ollama_has_model_reads_the_list_and_the_latest_tag():
    from app.adapters.ollama import has_model

    assert has_model(OLLAMA_LIST, "qwen3.5:9b-16k")
    assert has_model(OLLAMA_LIST, "gemma4")                 # no tag means :latest
    assert not has_model(OLLAMA_LIST, "qwen2.5-coder:14b-16k")
    assert not has_model(OLLAMA_LIST, "NAME")               # the header is not a model
    registry = "NAME  ID  SIZE  MODIFIED\nregistry.example:5000/team/model:latest  abc  1.0 GB  now\n"
    assert has_model(registry, "registry.example:5000/team/model")   # a port is not a tag


def _fake_ollama_list(monkeypatch, returncode=0, stdout=OLLAMA_LIST):
    from app.adapters import ollama

    monkeypatch.setattr(ollama.shutil, "which", lambda exe: "ollama")
    monkeypatch.setattr(ollama.subprocess, "run",
                        lambda *a, **k: SimpleNamespace(returncode=returncode, stdout=stdout))


def test_ollama_is_unavailable_when_its_model_is_not_installed(monkeypatch):
    from app.adapters import ollama

    _fake_ollama_list(monkeypatch)
    adapter = ollama.Ollama()
    adapter.model = "qwen3.5:9b-16k"
    assert adapter.available()
    adapter.model = "qwen2.5-coder:14b-16k"
    assert not adapter.available()
    adapter.model = None                                    # no model: every run would fail
    assert not adapter.available()


def test_ollama_is_unavailable_when_its_server_is_down(monkeypatch):
    from app.adapters import ollama

    calls = []
    monkeypatch.setattr(ollama.shutil, "which", lambda exe: "ollama")
    monkeypatch.setattr(ollama.subprocess, "run",
                        lambda args, **k: calls.append(args) or SimpleNamespace(returncode=1, stdout=OLLAMA_LIST))
    adapter = ollama.Ollama()
    adapter.model = "qwen3.5:9b-16k"                        # listed, but the command failed
    assert not adapter.available()
    assert calls == [["ollama", "list"]]


def test_check_health_gives_each_check_the_default_model(tmp_path):
    seen = {}

    class Sees(Adapter):
        name = "sees"
        executable = sys.executable

        def available(self):
            seen["model"] = self.model
            return True

    caps = tmp_path / "capabilities.yaml"
    caps.write_text("sees:\n  model: m:1\n", encoding="utf-8")
    shared = Sees()
    assert check_health({"sees": shared}, caps) == {"sees": True}
    assert seen["model"] == "m:1"
    assert shared.model is None                             # the shared adapter is untouched


def test_ollama_without_a_model_fails_with_a_clear_message(tmp_path):
    from app.adapters import ollama

    result = ollama.Ollama().run("brief", tmp_path)
    assert result.exit_code == ollama.EXIT_NO_MODEL
    assert "capabilities.yaml" in result.stderr


def test_ollama_asks_for_content_instead_of_edits():
    from app.adapters import ollama
    from app.adapters.base import Adapter

    assert Adapter.output_rules is None
    assert "cannot edit files" in ollama.Ollama.output_rules


# What `agy` writes in stream-json mode (trimmed to the fields the hub reads).
AGY_EVENTS = (
    '{"event": "init", "init": {"model": "gemini-4-neon-low"}}\n'
    '{"event": "step_update", "step_update": {"step_type": "tool", "tool_name": "write_file"}}\n'
    '{"event": "result", "result": {"status": "SUCCESS", "response": "done\\n",'
    ' "usage": {"input_tokens": 16308, "output_tokens": 249}}}\n'
)


def test_gemini_sends_the_brief_as_one_stream_json_message(monkeypatch, tmp_path):
    import json
    from datetime import datetime, timezone

    from app.adapters import gemini
    from app.adapters.base import Adapter

    sent = {}

    def fake_run(self, text, workdir):
        sent["text"] = text
        return self._result(datetime.now(timezone.utc), 0, AGY_EVENTS, "")

    monkeypatch.setattr(Adapter, "run", fake_run)
    brief = "Line one\nLine \"two\""
    result = gemini.Gemini().run(brief, tmp_path)

    assert sent["text"].count("\n") == 1          # one NDJSON line
    assert json.loads(sent["text"]) == {"event": "user", "message": {"content": brief}}
    assert result.stdout == "done\n"
    assert (result.tokens_in, result.tokens_out) == (16308, 249)
    assert result.exit_code == 0


def test_gemini_reports_a_failed_turn_as_a_failed_run():
    from datetime import datetime, timezone

    from app.adapters import gemini

    failed = '{"event": "result", "result": {"status": "ERROR", "error": "quota exhausted"}}\n'
    result = gemini.read_events(Fake()._result(datetime.now(timezone.utc), 0, failed, ""))
    assert result.exit_code == 1
    assert result.stderr == "quota exhausted"
    assert result.stdout == ""


def test_gemini_keeps_raw_output_when_there_is_no_result_event():
    from datetime import datetime, timezone

    from app.adapters import gemini

    raw = "Error: not signed in\n"
    result = gemini.read_events(Fake()._result(datetime.now(timezone.utc), 1, raw, ""))
    assert (result.stdout, result.exit_code, result.tokens_in) == (raw, 1, None)


def test_gemini_without_a_result_event_is_a_failed_run_even_with_exit_0():
    from datetime import datetime, timezone

    from app.adapters import gemini

    denied = "jetski: no output produced, a tool required the \"command\" permission\n"
    started = '{"event": "init", "session": "x"}\n'
    result = gemini.read_events(Fake()._result(datetime.now(timezone.utc), 0, started, denied))
    assert result.exit_code == 1
    assert "no output produced" in result.stderr


def test_gemini_runs_agy_headless_with_edits_and_a_sandbox():
    adapter = load_adapters()["gemini"]
    assert adapter.executable == "agy"
    assert adapter.check_args == ["models"]
    adapter.model = "gemini-4-neon-low"
    args = adapter.command_args()
    assert args[args.index("--input-format") + 1] == "stream-json"
    assert args[args.index("--mode") + 1] == "accept-edits"
    assert "--sandbox" in args
    # Terminal commands are allowed, for this run only, inside the sandbox, and
    # so is reading files outside the project (headless agy can't ask).
    assert json.loads(args[args.index("--settings") + 1]) == {
        "permissions": {"allow": ["command(*)", "read_file(*)"]}}
    assert args[-2:] == ["--model", "gemini-4-neon-low"]


def test_gemini_joins_its_settings_into_one():
    from app.adapters import gemini
    agent = gemini.Gemini()
    agent.run_args = [*agent.run_args, "--settings",
                      json.dumps({"permissions": {"allow": ["mcp(agent-hub_agent-hub/*)", "command(*)"]}})]
    args = agent.command_args()
    assert args.count("--settings") == 1
    settings = json.loads(args[args.index("--settings") + 1])
    assert settings == {"permissions": {"allow": ["command(*)", "read_file(*)", "mcp(agent-hub_agent-hub/*)"]}}
    assert args[:args.index("--settings")] == agent.run_args[:args.index("--settings")]
    assert gemini.merge_settings(["-p", "x"]) == ["-p", "x"]


OPENCODE_EVENTS = (
    '{"type":"text","part":{"text":"I will run the tests."}}\n'
    '{"type":"retry","error":{"message":"llama-server process has terminated"}}\n'
    '{"type":"tool_use","part":{"tool":"shell","state":{"status":"error",'
    '"error":"Permission denied: shell"}}}\n'
    '{"type":"step_finish","part":{"reason":"tool-calls","tokens":'
    '{"input":8641,"output":159,"reasoning":8,"cache":{"read":0,"write":10}}}}\n'
    'standalone server log\n'
    '{"type":"text","part":{"text":"The shell command was denied."}}\n'
    '{"type":"step_finish","part":{"reason":"stop","tokens":'
    '{"input":21,"output":91,"reasoning":true,"cache":{"read":9919,"write":0}}}}\n'
)


def _opencode_env():
    from app.settings import ROOT

    return {
        "OPENCODE_CONFIG": str(ROOT / "config" / "opencode" / "opencode.jsonc"),
        "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
        "OPENCODE_DISABLE_AUTOUPDATE": "1",
        "OPENCODE_DISABLE_FREE_MODELS": "1",
    }


def test_opencode_runs_headless_with_the_hub_config_and_parses_events(monkeypatch, tmp_path):
    from datetime import datetime, timezone
    from app.adapters.opencode import OpenCode

    def fake_run(name, executable, args, workdir, timeout_s, stdin=None, *, env=None):
        assert name == executable == "opencode"
        assert args == [
            "run", "--standalone", "--auto", "--format", "json", "--archived", "--model", "ollama/x",
        ]
        assert workdir == tmp_path
        assert timeout_s == adapter.run_timeout_s
        assert stdin == "Run the tests.\nReport the result."
        assert env == _opencode_env()
        return base.make_result(name, datetime.now(timezone.utc), 0, OPENCODE_EVENTS, "CLI warning\n")

    monkeypatch.setattr(base, "run_command", fake_run)
    adapter = OpenCode()
    adapter.model = "ollama/x"
    assert adapter.read_only_args is None

    result = adapter.run("Run the tests.\nReport the result.", tmp_path)

    assert result.exit_code == 0
    assert result.stdout == "I will run the tests.\n\nThe shell command was denied."
    assert result.stderr == ("Tool calls (1):\n  shell -> Permission denied: shell\nCLI warning\n"
                             "retry: llama-server process has terminated")
    assert (result.tokens_in, result.tokens_out, result.tokens_cached) == (18591, 258, 9919)


@pytest.mark.parametrize("exit_code", [0, EXIT_TIMED_OUT, EXIT_NOT_FOUND])
def test_opencode_without_a_stop_event_fails_and_keeps_raw_output(exit_code):
    from datetime import datetime, timezone
    from app.adapters.opencode import read_events

    raw = '{"type":"text","part":{"text":"partial reply"}}\nstandalone server log\n'
    result = read_events(base.make_result("opencode", datetime.now(timezone.utc), exit_code, raw, ""))

    assert result.exit_code == (exit_code or 1)
    assert result.stdout == raw
    assert result.stderr == "opencode finished without a final reply"
    assert (result.tokens_in, result.tokens_out) == (None, None)


@pytest.mark.parametrize("stop", ["", '{"type":"step_finish","part":{"reason":"stop"}}\n'])
def test_opencode_error_event_fails_even_when_the_cli_exits_zero(stop):
    from datetime import datetime, timezone
    from app.adapters.opencode import read_events

    raw = '{"type":"error","error":{"type":"provider.no-route","message":"Model unavailable: ollama/x"}}\n'
    result = read_events(base.make_result("opencode", datetime.now(timezone.utc), 0, raw + stop, ""))

    assert result.exit_code == 1
    if stop:
        assert result.stderr == "Model unavailable: ollama/x"
    else:
        assert result.stdout == raw
        assert result.stderr == "Model unavailable: ollama/x\nopencode finished without a final reply"


@pytest.mark.parametrize(("error", "note"), [('"plain text"', "plain text"), ("{}", "opencode reported an error"),
                                             ("null", "opencode reported an error")])
def test_opencode_error_event_without_a_message_still_says_why(error, note):
    from datetime import datetime, timezone
    from app.adapters.opencode import read_events

    raw = f'{{"type":"error","error":{error}}}\n{{"type":"step_finish","part":{{"reason":"stop"}}}}\n'
    result = read_events(base.make_result("opencode", datetime.now(timezone.utc), 0, raw, ""))

    assert result.exit_code == 1
    assert result.stderr == note


@pytest.mark.parametrize(("model", "job"), [("ollama/x", "qwen"), ("other/ollama/x", ""), (None, "")])
def test_opencode_uses_the_heavy_job_lock_only_for_ollama_models(model, job):
    from app.adapters.opencode import OpenCode

    adapter = OpenCode()
    adapter.model = model
    assert adapter.heavy_job == job


@pytest.mark.parametrize(("model", "listing", "exit_code", "available"), [
    ("ollama/x", "other/y\n ollama/x \n", 0, True),
    ("ollama/x", "ollama/xyz\n", 0, False),
    (None, "ollama/x\n", 0, False),
    ("ollama/x", "ollama/x\n", 1, False),
    ("ollama/x", "", EXIT_NOT_FOUND, False),
])
def test_opencode_health_requires_a_successful_listing_with_the_model(
    monkeypatch, model, listing, exit_code, available,
):
    from datetime import datetime, timezone
    from app.adapters.opencode import OpenCode
    from app.settings import ROOT

    def fake_run(name, executable, args, workdir, timeout_s, stdin=None, *, env=None):
        assert model is not None
        assert name == executable == "opencode"
        assert args == ["models", "--standalone"]
        assert workdir == ROOT
        assert timeout_s == 60
        assert stdin is None
        assert env == _opencode_env()
        return base.make_result(name, datetime.now(timezone.utc), exit_code, listing, "")

    monkeypatch.setattr(base, "run_command", fake_run)
    adapter = OpenCode()
    adapter.model = model
    assert adapter.health_checks_model is True
    assert adapter.available() is available



def test_codex_briefs_say_not_to_start_a_browser():
    from app.adapters.codex import NO_BROWSER_RULE
    from app.packer import OUTPUT_RULES

    adapters = load_adapters()
    rules = adapters["codex"].output_rules
    assert rules.startswith(OUTPUT_RULES) and rules.endswith(NO_BROWSER_RULE)
    assert "browser" in rules.splitlines()[-1]
    assert adapters["claude_code"].output_rules is None      # the others keep the shared rules


def test_opencode_lists_tool_calls_in_the_log():
    from datetime import datetime, timezone
    from app.adapters.opencode import read_events

    raw = (
        '{"type":"tool_use","part":{"tool":"read","state":{"status":"completed","input":{"path":"src/a.py"}}}}\n'
        '{"type":"tool_use","part":{"tool":"shell","state":{"status":"completed",'
        '"input":{"command":"python  run_tests.py\\n --fast"},"output":"ok"}}}\n'
        '{"type":"tool_use","part":{"tool":"read","state":{"status":"error","input":{"path":"C:/x/y"},'
        '"error":"Permission denied: external_directory"}}}\n'
        '{"type":"tool_use","part":{"tool":"question","state":{"status":"error","input":{"questions":[]}}}}\n'
        '{"type":"step_finish","part":{"reason":"stop"}}\n'
    )
    result = read_events(base.make_result("opencode", datetime.now(timezone.utc), 0, raw, ""))

    assert result.exit_code == 0
    assert result.stderr == (
        "Tool calls (4):\n"
        "  read: src/a.py\n"
        "  shell: python run_tests.py --fast\n"
        "  read: C:/x/y -> Permission denied: external_directory\n"
        "  question -> failed"
    )


def test_opencode_tool_list_is_capped_and_notes_stay_last():
    from datetime import datetime, timezone
    from app.adapters import opencode

    call = '{"type":"tool_use","part":{"tool":"glob","state":{"status":"completed","input":{"pattern":"%s"}}}}\n'
    raw = "".join(call % ("x" * 200 if n == 0 else f"p{n}") for n in range(opencode.MAX_TOOL_LINES + 5))
    result = opencode.read_events(base.make_result("opencode", datetime.now(timezone.utc), 0, raw, ""))

    lines = result.stderr.splitlines()
    assert lines[0] == f"Tool calls ({opencode.MAX_TOOL_LINES + 5}):"
    assert lines[1] == "  glob: " + "x" * 117 + "..."
    assert lines[-2] == "  ... and 5 more"
    assert lines[-1] == "opencode finished without a final reply"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows paths: drive letters, case-blind")
def test_opencode_tool_paths_inside_the_project_are_relative():
    from pathlib import Path
    from app.adapters.opencode import tool_line

    project = Path("C:/Work/Proj")

    def line(tool, given, **state):
        return tool_line({"tool": tool, "state": {"status": "completed", "input": given, **state}}, project)

    assert line("read", {"path": "C:\\Work\\Proj\\src\\a.py"}) == "read: src/a.py"
    assert line("read", {"path": "c:/work/proj"}) == "read: ."
    assert line("glob", {"path": "C:\\Work\\Proj", "pattern": "**/*.py"}) == "glob: **/*.py"
    assert line("read", {"path": "C:/Work/Project2/x.py"}) == "read: C:/Work/Project2/x.py"
    assert line("shell", {"command": "python run.py"}) == "shell: python run.py"


def test_opencode_tool_log_hides_secrets_and_keeps_only_known_fields():
    from app.adapters.opencode import tool_line

    secret = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    command = tool_line({"tool": "shell", "state": {"status": "error",
                         "input": {"command": f"curl -H 'Authorization: token {secret}' https://x"},
                         "error": f"bad token {secret}"}})
    assert secret not in command and "[hidden]" in command
    url = tool_line({"tool": "webfetch", "state": {"input": {"url": "https://user:pa55word@example.com/a"}}})
    assert "pa55word" not in url
    write = tool_line({"tool": "write", "state": {"input": {"content": "API_KEY=abc", "filePath": "a.env"}}})
    assert write == "write: a.env"
    code = tool_line({"tool": "execute", "state": {"input": {"code": "const k = 'abc'"}}})
    assert code == "execute"


def test_opencode_quota_message_stays_at_the_end_of_the_log():
    from datetime import datetime, timezone
    from app import limits
    from app.adapters import opencode

    call = '{"type":"tool_use","part":{"tool":"read","state":{"input":{"path":"src/%s.py"}}}}\n'
    raw = call % ("dir/" * 28 + "file") * opencode.MAX_TOOL_LINES
    quota = "You have hit your usage limit."
    result = opencode.read_events(base.make_result("opencode", datetime.now(timezone.utc), 1, raw, quota))

    assert len(result.stderr) > 4000
    assert result.stderr.splitlines()[0].startswith("Tool calls")
    assert limits.hit_limit(result.exit_code, result.stderr) == limits.hit_limit(1, quota)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows paths: drive letters, case-blind")
def test_opencode_relative_paths_resolve_dot_dot_first():
    from pathlib import Path
    from app.adapters.opencode import tool_line

    project = Path("C:/Work/Proj")
    line = tool_line({"tool": "read", "state": {"input": {"path": "C:/Work/Proj/../outside.txt"}}}, project)
    assert line == "read: C:/Work/Proj/../outside.txt"
    inside = tool_line({"tool": "read", "state": {"input": {"path": "C:/Work/Proj/src/../a.py"}}}, project)
    assert inside == "read: a.py"


def test_a_run_gets_the_adapters_own_environment(monkeypatch, tmp_path):
    seen = []

    def run_command(*args, **options):
        seen.append(options["env"])
        return base.make_result("claude_code", datetime.now(timezone.utc), 0, "", "")

    monkeypatch.setattr(base, "run_command", run_command)
    claude = load_adapters()["claude_code"]
    claude.run("x", tmp_path)
    claude.env = {"MCP_CONNECTION_NONBLOCKING": "0"}
    claude.run("x", tmp_path)
    assert seen == [None, {"MCP_CONNECTION_NONBLOCKING": "0"}]
