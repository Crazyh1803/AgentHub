"""The Log in / Start buttons (app/fixes.py). No test opens a window."""

import sys
from pathlib import Path

import pytest

from app import core, fixes
from app.routes import fixes as routes

REAL_FILE = Path(__file__).resolve().parents[1] / "config" / "fixes.yaml"


@pytest.fixture
def opened(monkeypatch):
    """The commands whose window would have opened."""
    commands = []
    monkeypatch.setattr(fixes, "open_window", lambda fix: commands.append(fix.run))
    return commands


@pytest.fixture
def tool(monkeypatch):
    """A tool called comfyui, down until a test says otherwise, with a button."""
    class Tool:
        up = False

        def available(self):
            return self.up

    made = Tool()
    fixes.FIXES_FILE.write_text(f"comfyui:\n  label: Start\n  run: ['{Path(sys.executable).as_posix()}', serve]\n",
                                encoding="utf-8")
    monkeypatch.setattr(core, "tools", {"comfyui": made})
    monkeypatch.setattr(core, "tool_health", {"comfyui": False})
    return made


def test_the_hubs_own_file_names_only_things_the_hub_knows():
    entries = fixes.load(REAL_FILE)
    assert {"claude_code", "codex", "gemini", "ollama", "comfyui", "github"} <= set(entries)
    assert all(fix.check or name in core.adapters or name in core.tools for name, fix in entries.items())


def test_a_broken_entry_or_file_gives_no_button():
    fixes.FIXES_FILE.write_text("a: nonsense\nb:\n  run: not a list\nc:\n  run: [no-such-program-here]\n", encoding="utf-8")
    assert set(fixes.load()) == {"c"} and fixes.get("c") is None
    fixes.FIXES_FILE.write_text("a: [", encoding="utf-8")
    assert fixes.load() == {}


def test_every_part_of_the_command_is_quoted():
    assert fixes.powershell_line(["C:/My Tools/it's.bat", "a;b", "$x"]) == "& 'C:/My Tools/it''s.bat' 'a;b' '$x'"


def test_start_opens_the_window_then_waits_until_it_is_up(client, tool, opened):
    assert 'hx-post="/fix/comfyui"' in client.get("/settings?tab=agents").text

    waiting = client.post("/fix/comfyui").text
    assert opened == [[Path(sys.executable).as_posix(), "serve"]]
    assert 'hx-get="/fix/comfyui?tries=1"' in waiting
    assert 'hx-get="/fix/comfyui?tries=2"' in client.get("/fix/comfyui?tries=1").text

    tool.up = True
    ready = client.get("/fix/comfyui?tries=2").text
    assert "comfyui is ready" in ready and "comfyui: available" in ready and "hx-get" not in ready
    assert core.tool_health == {"comfyui": True}
    assert 'hx-post="/fix/comfyui"' not in client.get("/settings?tab=agents").text
    assert len(opened) == 1


def test_waiting_ends_with_a_way_to_try_again(client, tool, opened):
    answer = client.get(f"/fix/comfyui?tries={routes.MAX_TRIES}").text
    assert "Still not working" in answer and 'hx-post="/fix/comfyui"' in answer and "hx-get" not in answer


def test_nothing_opens_when_it_is_already_up(client, tool, opened):
    tool.up = True
    assert "comfyui is ready" in client.post("/fix/comfyui").text
    assert opened == []


def test_only_entries_in_the_file_can_be_started(client, opened):
    assert client.post("/fix/powershell").status_code == 404
    assert client.get("/fix/powershell").status_code == 404
    assert opened == []


def test_a_logged_out_agent_has_the_button_on_every_page(client, monkeypatch, opened):
    fixes.FIXES_FILE.write_text(f"claude_code:\n  label: Log in\n  run: ['{Path(sys.executable).as_posix()}']\n",
                                encoding="utf-8")
    monkeypatch.setattr(core.adapters["claude_code"], "executable", sys.executable)
    monkeypatch.setattr(core, "logged_out", {"claude_code": "Claude is logged out."})
    page = client.get("/").text
    assert 'id="login-claude_code"' in page and ">Log in</button>" in page

    monkeypatch.setattr(routes, "check_health", lambda *_: {"claude_code": True})
    assert 'id="login-claude_code" hx-swap-oob="delete"' in client.post("/fix/claude_code").text
    assert "Claude is logged out" not in client.get("/").text


def test_a_service_is_checked_with_its_own_command(client):
    python = Path(sys.executable).as_posix()
    fixes.FIXES_FILE.write_text(f"github:\n  label: Log in\n  run: ['{python}']\n"
                                f"  check: ['{python}', -c, 'import sys; sys.exit(1)']\n", encoding="utf-8")
    fixes.check_services()
    page = client.get("/settings?tab=agents").text
    assert "github: unavailable" in page and 'hx-post="/fix/github"' in page
