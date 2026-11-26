import sys

import pytest
from conftest import FakeTool

from app.adapters.base import EXIT_NOT_FOUND
from app.router import pick_tool
from app.tools import can_drive, check_tools, load_tools
from app.tools.base import EXIT_BAD_INPUT, ParamError, Tool, parse_params


def test_parameters_are_name_value_lines():
    text = "width = 40\n\n# a comment\nlabel=Hello world\n"
    assert parse_params(text) == {"width": "40", "label": "Hello world"}


def test_a_line_without_name_value_is_refused():
    with pytest.raises(ParamError, match="Line 2"):
        parse_params("width=40\njust text\n")


def test_a_tool_run_records_its_command_and_output(tmp_path):
    result = FakeTool().run("width=40\nheight=10", tmp_path)

    assert result.exit_code == 0, result.stderr
    assert result.agent == "faketool"
    assert result.stdout.strip() == "rendered"
    assert (tmp_path / "out" / "params.txt").read_text().strip() == "height=10 width=40"
    assert result.command.startswith(sys.executable)
    assert result.command.endswith("height=10 width=40")


def test_bad_parameters_run_nothing(tmp_path):
    result = FakeTool().run("not a parameter", tmp_path)

    assert result.exit_code == EXIT_BAD_INPUT
    assert "Line 1" in result.stderr
    assert "not run" in result.command
    assert not (tmp_path / "out").exists()


def test_a_missing_program_is_exit_127_and_unavailable(tmp_path):
    class Missing(FakeTool):
        executable = "no-such-program-for-the-hub"

    assert Missing().run("", tmp_path).exit_code == EXIT_NOT_FOUND
    assert check_tools({"missing": Missing(), "fake": FakeTool()}) == {"missing": False, "fake": True}


def test_command_line_quotes_arguments_with_spaces(tmp_path):
    assert FakeTool().command_line("label=two words", tmp_path).endswith('"label=two words"')


def test_load_tools_finds_only_tool_subclasses():
    assert all(isinstance(tool, Tool) for tool in load_tools().values())


def test_can_drive_comes_from_capabilities(tmp_path):
    caps = tmp_path / "capabilities.yaml"
    caps.write_text("openscad:\n  can_drive: [hub, claude_code]\ncodex:\n  route: cli\n", encoding="utf-8")

    assert can_drive("openscad", caps) == ["hub", "claude_code"]
    assert can_drive("codex", caps) == []
    assert can_drive("openscad", tmp_path / "missing.yaml") == []


def test_router_sends_a_task_to_an_available_hub_tool():
    route = pick_tool("openscad", {"openscad": True}, ["hub"])
    assert route.agent == "openscad"
    assert "no agent" in route.reason


@pytest.mark.parametrize("health, drivers, problem", [
    ({}, ["hub"], "no tool adapter"),
    ({"openscad": True}, ["claude_code"], "can_drive"),
    ({"openscad": False}, ["hub"], "unavailable"),
])
def test_router_never_falls_back_from_a_tool_to_an_agent(health, drivers, problem):
    route = pick_tool("openscad", health, drivers)
    assert route.agent is None
    assert problem in route.reason
