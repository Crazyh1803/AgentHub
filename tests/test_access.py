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
