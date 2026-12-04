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
