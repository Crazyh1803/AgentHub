"""The Log in / Start buttons (app/fixes.py). No test opens a window."""

import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from app import core, fixes
from app.routes import fixes as routes

REAL_FILE = Path(__file__).resolve().parents[1] / "config" / "fixes.yaml"


@pytest.fixture
def opened(monkeypatch):
    """The commands whose window would have opened."""
    commands = []
    monkeypatch.setattr(routes, "_opened", {})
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
    fixes.FIXES_FILE.write_bytes(b"\xff\xfe\x00a")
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


def test_two_presses_at_once_open_one_window(client, tool, opened):
    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(lambda _: client.post("/fix/comfyui").text, range(4)))
    assert len(opened) == 1 and all('hx-get="/fix/comfyui' in text for text in answers)


def test_two_names_for_one_server_open_one_window(client, tool, opened, monkeypatch):
    fixes.FIXES_FILE.write_text(fixes.FIXES_FILE.read_text(encoding="utf-8")
                                + fixes.FIXES_FILE.read_text(encoding="utf-8").replace("comfyui", "other"), encoding="utf-8")
    monkeypatch.setitem(core.tools, "other", type(tool)())
    client.post("/fix/comfyui")
    assert 'hx-get="/fix/other' in client.post("/fix/other").text and len(opened) == 1


def test_ready_clears_the_other_button_but_not_the_one_that_asked(client, tool, opened):
    tool.up = True
    from_banner = client.post("/fix/comfyui", headers={"HX-Target": "login-comfyui"}).text
    assert 'id="fix-comfyui" hx-swap-oob="delete"' in from_banner and 'id="login-comfyui"' not in from_banner
    assert 'id="fix-comfyui"' not in client.post("/fix/comfyui", headers={"HX-Target": "fix-comfyui"}).text


def test_a_server_that_already_runs_is_not_started_again(monkeypatch):
    started = []
    monkeypatch.setattr(fixes.launch, "start_console", lambda *a, **k: started.append(a))
    up = fixes.Fix("Start", [sys.executable], running=[sys.executable, "-c", "pass"], problem="no model")
    with pytest.raises(fixes.FixError, match="no model"):
        fixes.open_window(up)
    assert started == []


def test_the_sketch_form_offers_start_and_drops_its_down_line(client, tool, opened):
    from app.core import templates
    form = templates.get_template("_sketch_form.html")
    text = form.render(comfy_up=False, sketch_form={}, project={"uid": "x"})
    assert 'id="down-comfyui"' in text and 'hx-post="/fix/comfyui"' in text and "ak-comfy" not in text
    tool.up = True
    assert 'id="down-comfyui" hx-swap-oob="delete"' in client.post("/fix/comfyui").text
    fixes.FIXES_FILE.unlink()
    assert "ak-comfy" in form.render(comfy_up=False, sketch_form={}, project={"uid": "x"})


def test_nothing_opens_when_it_is_already_up(client, tool, opened):
    tool.up = True
    assert "comfyui is ready" in client.post("/fix/comfyui").text
    assert opened == []


def test_only_entries_in_the_file_can_be_started(client, opened):
    assert client.post("/fix/powershell").status_code == 404
    assert client.get("/fix/powershell").status_code == 404
    assert client.get("/fix/comfyui?tries=-5").status_code == 422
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
