from pathlib import Path

from app import access
from app.access import Access, extend, for_project, merge_allowed_tools


def write_config(tmp_path, text):
    path = tmp_path / "access.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_no_file_or_no_entry_means_no_extra_access(tmp_path):
    assert for_project("Anything", tmp_path / "missing.yaml") == Access()
    path = write_config(tmp_path, "projects:\n  Other:\n    commands: [python]\n")
    assert for_project("Mine", path) == Access()


def test_reads_folders_and_commands(tmp_path):
    path = write_config(tmp_path, (
        "projects:\n"
        "  Mine:\n"
        "    folders: [C:/AI/Avatar, ~/Songs]\n"
        "    commands: [python, '  ', ffmpeg]\n"))
    got = for_project("Mine", path)
    assert got.folders == (Path("C:/AI/Avatar"), Path("~/Songs").expanduser())
    assert got.commands == ("python", "ffmpeg")


def test_claude_gets_folders_and_command_rules(tmp_path):
    grant = Access((tmp_path, tmp_path / "missing"), ("python", "ffmpeg"))
    args = extend("claude_code", ["-p"], grant)
    assert args == ["-p", "--add-dir", tmp_path.as_posix(),
                    "--allowedTools", "Bash(python:*)", "Bash(ffmpeg:*)"]


def test_claude_rules_join_the_agent_tools_flag(tmp_path):
    args = extend("claude_code", ["-p", "--allowedTools", "mcp__agent-hub"], Access((), ("python",)))
    assert args == ["-p", "--allowedTools", "mcp__agent-hub", "Bash(python:*)"]
    assert args.count("--allowedTools") == 1


def test_codex_gets_folders_only_and_others_nothing(tmp_path):
    grant = Access((tmp_path,), ("python",))
    assert extend("codex", ["exec"], grant) == ["exec", "--add-dir", tmp_path.as_posix()]
    assert extend("gemini", ["--sandbox"], grant) == ["--sandbox"]
    assert extend("ollama", [], grant) == []


def test_nothing_granted_leaves_args_alone():
    assert extend("claude_code", ["-p"], Access()) == ["-p"]
    assert merge_allowed_tools(["-p"], []) == ["-p"]


def test_the_config_file_is_the_hubs():
    assert access.CONFIG_FILE.parts[-2:] == ("config", "access.yaml")


def test_full_access_needs_true_and_the_projects_own_folder(tmp_path):
    mine = tmp_path / "Mine"
    mine.mkdir()
    path = write_config(tmp_path, (
        "projects:\n"
        "  Mine:\n"
        "    full_access: true\n"
        f"    project_folder: {mine.as_posix()}\n"
        "  NoFolder:\n"
        "    full_access: true\n"
        "  Quoted:\n"
        "    full_access: 'yes'\n"
        f"    project_folder: {mine.as_posix()}\n"))
    assert for_project("Mine", path, project_folder=mine).full is True
    assert for_project("Mine", path, project_folder=tmp_path / "Imposter").full is False
    assert for_project("Mine", path).full is False
    assert for_project("NoFolder", path, project_folder=mine).full is False
    assert for_project("Quoted", path, project_folder=mine).full is False
    assert for_project("Other", path, project_folder=mine).full is False


def test_full_access_lifts_each_agents_limits():
    full = Access(full=True)
    assert extend("claude_code", ["-p", "--permission-mode", "acceptEdits"], full) == \
        ["-p", "--permission-mode", "bypassPermissions"]
    assert extend("codex", ["exec", "--sandbox", "workspace-write"], full) == \
        ["exec", "--sandbox", "danger-full-access"]
    assert extend("gemini", ["--mode", "accept-edits", "--sandbox", "--settings", "{}"], full) == \
        ["--mode", "accept-edits", "--settings", "{}"]
    assert extend("ollama", ["run"], full) == ["run"]


def test_full_access_adds_the_flag_when_missing_and_keeps_grants(tmp_path):
    grant = Access((tmp_path,), ("python",), full=True)
    assert extend("claude_code", ["-p"], grant) == [
        "-p", "--permission-mode", "bypassPermissions", "--add-dir", tmp_path.as_posix(),
        "--allowedTools", "Bash(python:*)"]


def test_the_real_adapters_get_full_access():
    from app.adapters.claude_code import ClaudeCode
    from app.adapters.codex import Codex
    from app.adapters.gemini import Gemini
    full = Access(full=True)
    claude = extend("claude_code", ClaudeCode.run_args, full)
    assert claude[claude.index("--permission-mode") + 1] == "bypassPermissions"
    codex = extend("codex", Codex.run_args, full)
    assert codex[codex.index("--sandbox") + 1] == "danger-full-access"
    assert "--sandbox" not in extend("gemini", Gemini.run_args, full)
    assert ClaudeCode.run_args[-1] == "acceptEdits"  # the adapter itself is untouched


def _opencode_rules(args):
    import json
    assert args.count("--hub-permissions") == 1
    return json.loads(args[args.index("--hub-permissions") + 1])


def test_opencode_gets_folder_and_command_rules(tmp_path):
    args = extend("opencode", ["run"], Access((tmp_path, tmp_path / "missing"), ("python", "C:/x/ffmpeg.exe")))
    assert args[0] == "run"
    assert _opencode_rules(args) == [
        {"action": "external_directory", "resource": f"{tmp_path.resolve().as_posix()}/*", "effect": "allow"},
        {"action": "shell", "resource": "python *", "effect": "allow"},
        {"action": "shell", "resource": "C:/x/ffmpeg.exe *", "effect": "allow"},
        *access.hub_shell_denies(access.OPENCODE_CONFIG),
    ]


def test_opencode_git_grant_does_not_reopen_git_push():
    rules = _opencode_rules(extend("opencode", ["run"], Access(commands=("git",))))
    assert rules[0] == {"action": "shell", "resource": "git *", "effect": "allow"}
    denied = {r["resource"] for r in rules[1:] if r["effect"] == "deny"}
    assert {"git push *", "git * push *", "git reset --hard *", "git clean *"} <= denied


def test_opencode_folder_rules_use_the_resolved_path(monkeypatch, tmp_path):
    (tmp_path / "ref").mkdir()
    monkeypatch.chdir(tmp_path)
    rules = _opencode_rules(extend("opencode", ["run"], Access((Path("ref"),))))
    assert rules[0]["resource"] == f"{(tmp_path / 'ref').resolve().as_posix()}/*"


def test_opencode_with_nothing_granted_keeps_args():
    assert extend("opencode", ["run", "--auto"], Access()) == ["run", "--auto"]


def test_opencode_full_access_undoes_the_deny_rules_but_git_push():
    rules = _opencode_rules(extend("opencode", ["run"], Access(full=True)))
    allowed = {(r["action"], r["resource"]) for r in rules if r["effect"] == "allow"}
    assert {("external_directory", "*"), ("webfetch", "*"), ("websearch", "*"), ("shell", "*")} <= allowed
    assert rules[-2:] == access.PUSH_DENIES


def test_opencode_rules_reach_the_cli_as_config_not_as_a_flag(monkeypatch, tmp_path):
    import json
    from app.adapters import base, opencode

    seen = {}

    def fake_run(name, executable, args, workdir, timeout_s, stdin=None, *, env=None):
        seen.update(args=args, env=env)
        return base.make_result(name, base.datetime.now(base.timezone.utc), 1, "", "")

    monkeypatch.setattr(base, "run_command", fake_run)
    adapter = opencode.OpenCode()
    adapter.model = "ollama/x"
    adapter.run_args = extend("opencode", adapter.run_args, Access((tmp_path,), ("python",)))
    adapter.run("brief", tmp_path)

    assert "--hub-permissions" not in seen["args"]
    assert seen["args"][-2:] == ["--model", "ollama/x"]
    assert json.loads(seen["env"]["OPENCODE_CONFIG_CONTENT"]) == {"permissions": [
        {"action": "external_directory", "resource": f"{tmp_path.resolve().as_posix()}/*", "effect": "allow"},
        {"action": "shell", "resource": "python *", "effect": "allow"},
        *access.hub_shell_denies(access.OPENCODE_CONFIG),
    ]}


def test_opencode_without_rules_sends_no_config_content(monkeypatch, tmp_path):
    from app.adapters import base, opencode

    seen = {}

    def fake_run(name, executable, args, workdir, timeout_s, stdin=None, *, env=None):
        seen.update(env=env)
        return base.make_result(name, base.datetime.now(base.timezone.utc), 1, "", "")

    monkeypatch.setattr(base, "run_command", fake_run)
    opencode.OpenCode().run("brief", tmp_path)
    assert "OPENCODE_CONFIG_CONTENT" not in seen["env"]


def test_hub_shell_denies_come_from_the_opencode_config(tmp_path):
    config = tmp_path / "opencode.jsonc"
    config.write_text('// note\n{"permissions": [\n  // inline\n'
                      '  {"action": "shell", "resource": "x *", "effect": "deny"},\n'
                      '  {"action": "webfetch", "resource": "*", "effect": "deny"},\n'
                      '  {"action": "shell", "resource": "y *", "effect": "allow"}\n]}\n', encoding="utf-8")
    assert access.hub_shell_denies(config) == [{"action": "shell", "resource": "x *", "effect": "deny"}]
    assert access.hub_shell_denies(tmp_path / "missing.jsonc") == access.PUSH_DENIES
    (tmp_path / "bad.jsonc").write_text("{not json", encoding="utf-8")
    assert access.hub_shell_denies(tmp_path / "bad.jsonc") == access.PUSH_DENIES


def test_the_real_opencode_config_denies_both_push_forms():
    resources = {r["resource"] for r in access.hub_shell_denies(access.OPENCODE_CONFIG)}
    assert {"git push *", "git * push *", "git reset --hard *", "git clean *"} <= resources
