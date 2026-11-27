import io
import os
import json
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import FakeTool

from app import mcp_config
from app.mcp_server import CALL_LOG, Server, serve, tools_for
from app.settings import ROOT


def talk(server, *messages):
    """Send JSON-RPC lines to the server; the replies, parsed."""
    stdin = io.StringIO("".join(json.dumps(m) + "\n" for m in messages))
    stdout = io.StringIO()
    serve(server, stdin, stdout)
    return [json.loads(line) for line in stdout.getvalue().splitlines()]


@pytest.fixture
def server(tmp_path):
    return Server(tmp_path, {"faketool": FakeTool()})


def test_handshake_and_tool_list(server):
    replies = talk(server,
                   {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                   {"jsonrpc": "2.0", "method": "notifications/initialized"},
                   {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert [r["id"] for r in replies] == [1, 2]         # nothing back for a notification
    assert replies[0]["result"]["capabilities"] == {"tools": {}}
    [tool] = replies[1]["result"]["tools"]
    assert tool["name"] == "faketool"
    assert "params" in tool["inputSchema"]["properties"]


def test_a_call_runs_the_tool_in_the_project_and_logs_it(server, tmp_path):
    [reply] = talk(server, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                            "params": {"name": "faketool", "arguments": {"params": "width=50"}}})
    result = reply["result"]
    assert result["isError"] is False
    assert "exit code: 0" in result["content"][0]["text"]
    assert (tmp_path / "out" / "params.txt").read_text() == "width=50"
    log = (tmp_path / CALL_LOG).read_text(encoding="utf-8")
    assert "faketool, exit code 0" in log and "width=50" in log


def test_bad_input_and_unknown_tools_come_back_as_errors(server):
    replies = talk(server,
                   {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                    "params": {"name": "faketool", "arguments": {"params": "not a parameter"}}},
                   {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "nope"}},
                   {"jsonrpc": "2.0", "id": 6, "method": "resources/list"})
    assert replies[0]["result"]["isError"] and "exit code: 126" in replies[0]["result"]["content"][0]["text"]
    assert replies[1]["result"]["isError"]
    assert replies[2]["error"]["code"] == -32601


def test_only_tools_the_agent_may_drive_are_offered(tmp_path):
    capabilities = tmp_path / "capabilities.yaml"
    capabilities.write_text("openscad:\n  can_drive: [hub, claude_code]\nblender:\n  can_drive: [hub]\n",
                            encoding="utf-8")
    assert list(tools_for("claude_code", capabilities)) == ["openscad"]
    assert list(tools_for("codex", capabilities)) == []


def test_enable_and_disable_keep_other_servers(tmp_path):
    (tmp_path / ".mcp.json").write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}), encoding="utf-8")
    mcp_config.enable(tmp_path)
    assert mcp_config.is_enabled(tmp_path)
    servers = json.loads((tmp_path / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert set(servers) == {"other", "agent-hub"}
    assert servers["agent-hub"]["args"][:2] == ["-m", "app.mcp_server"]

    mcp_config.disable(tmp_path)
    assert json.loads((tmp_path / ".mcp.json").read_text(encoding="utf-8")) == {"mcpServers": {"other": {"command": "x"}}}


def test_disable_removes_a_file_the_hub_made(tmp_path):
    mcp_config.enable(tmp_path)
    mcp_config.disable(tmp_path)
    assert not (tmp_path / ".mcp.json").exists()
    assert not mcp_config.is_enabled(tmp_path)


def test_each_agent_gets_the_server_its_own_way(tmp_path):
    claude = mcp_config.agent_args("claude_code", tmp_path)
    config = json.loads(claude[claude.index("--mcp-config") + 1])
    assert config["mcpServers"]["agent-hub"]["args"][-2:] == ["--agent", "claude_code"]
    assert claude[-2:] == ["--allowedTools", "mcp__agent-hub"]
    codex = mcp_config.agent_args("codex", tmp_path)
    assert 'mcp_servers.agent-hub.default_tools_approval_mode="approve"' in codex
    assert mcp_config.agent_args("ollama", tmp_path) == []
    gemini = mcp_config.agent_args("gemini", tmp_path)
    assert json.loads(gemini[1]) == {"permissions": {"allow": ["mcp(agent-hub_agent-hub/*)"]}}


def test_enable_writes_an_agy_plugin_and_disable_removes_it(tmp_path):
    (tmp_path / ".agents" / "skills").mkdir(parents=True)        # the project's own agy files
    mcp_config.enable(tmp_path)
    plugin = tmp_path / ".agents" / "plugins" / "agent-hub"
    assert json.loads((plugin / "plugin.json").read_text(encoding="utf-8"))["name"] == "agent-hub"
    entry = json.loads((plugin / "mcp_config.json").read_text(encoding="utf-8"))["mcpServers"]["agent-hub"]
    assert entry["args"][-2:] == ["--agent", "gemini"]
    mcp_config.disable(tmp_path)
    assert not (tmp_path / ".agents" / "plugins").exists()
    assert (tmp_path / ".agents" / "skills").is_dir()              # left alone
    (tmp_path / ".agents" / "skills").rmdir()
    mcp_config.enable(tmp_path)
    mcp_config.disable(tmp_path)
    assert not (tmp_path / ".agents").exists()


def test_the_real_server_starts_from_its_entry(tmp_path):
    """Starts app.mcp_server the way an agent CLI would, from the entry."""
    entry = mcp_config.server_entry(tmp_path, "claude_code")
    message = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}) + "\n"
    done = subprocess.run([entry["command"], *entry["args"]], input=message, capture_output=True,
                          text=True, encoding="utf-8", timeout=60, cwd=tmp_path,
                          env={**os.environ, **entry["env"]})
    assert done.returncode == 0, done.stderr
    names = [tool["name"] for tool in json.loads(done.stdout)["result"]["tools"]]
    assert "openscad" in names and "comfyui" in names
    assert entry["command"] == Path(sys.executable).as_posix()
    assert entry["env"]["PYTHONPATH"] == ROOT.as_posix()
