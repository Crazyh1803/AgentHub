import json
"""Adapter tests use the Python interpreter as a stand-in CLI, so they need
neither claude nor codex installed and spend no quota."""

import sys
import time
from types import SimpleNamespace

from app.adapters import check_health, load_adapters, run_timeout_s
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
    assert list(adapters) == ["claude_code", "codex", "gemini", "ollama"]
    assert adapters["claude_code"].executable == "claude"
    assert adapters["claude_code"].run_args[0] == "-p"
    assert adapters["codex"].run_args[0] == "exec"


def test_check_health_reports_each_adapter():
    assert check_health({"fake": Fake(), "missing": Missing()}) == {"fake": True, "missing": False}


def test_the_model_flag_goes_before_the_stdin_marker():
    codex = load_adapters()["codex"]
    assert codex.command_args() == ["exec", "--sandbox", "workspace-write", "-"]
    codex.model = "some-model"
    assert codex.command_args() == ["exec", "--sandbox", "workspace-write", "--model", "some-model", "-"]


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
    # Terminal commands are allowed, for this run only, inside the sandbox.
    assert json.loads(args[args.index("--settings") + 1]) == {"permissions": {"allow": ["command(*)"]}}
    assert args[-2:] == ["--model", "gemini-4-neon-low"]


def test_gemini_joins_its_settings_into_one():
    from app.adapters import gemini
    agent = gemini.Gemini()
    agent.run_args = [*agent.run_args, "--settings",
                      json.dumps({"permissions": {"allow": ["mcp(agent-hub_agent-hub/*)", "command(*)"]}})]
    args = agent.command_args()
    assert args.count("--settings") == 1
    settings = json.loads(args[args.index("--settings") + 1])
    assert settings == {"permissions": {"allow": ["command(*)", "mcp(agent-hub_agent-hub/*)"]}}
    assert args[:args.index("--settings")] == agent.run_args[:args.index("--settings")]
    assert gemini.merge_settings(["-p", "x"]) == ["-p", "x"]



def test_codex_briefs_say_not_to_start_a_browser():
    from app.adapters.codex import NO_BROWSER_RULE
    from app.packer import OUTPUT_RULES

    adapters = load_adapters()
    rules = adapters["codex"].output_rules
    assert rules.startswith(OUTPUT_RULES) and rules.endswith(NO_BROWSER_RULE)
    assert "browser" in rules.splitlines()[-1]
    assert adapters["claude_code"].output_rules is None      # the others keep the shared rules
