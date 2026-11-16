from app.db import TASK_TYPES
from app.router import load_routing, pick_agent
from app.settings import ROOT

GAME = {"name": "game", "default_agents": {"code": "codex", "review": "claude_code", "images": "comfyui"}}
ROUTING = {"defaults": {"code": "claude_code", "docs": "codex"}, "fallback": ["claude_code", "codex"]}
BOTH_UP = {"claude_code": True, "codex": True}


def test_the_agent_set_on_the_task_wins():
    route = pick_agent("claude_code", "code", GAME, ROUTING, BOTH_UP)
    assert route.agent == "claude_code"
    assert route.reason == "chosen on the task"
    assert route.skipped == []


def test_auto_uses_the_project_type_default_before_routing_yaml():
    route = pick_agent("auto", "code", GAME, ROUTING, BOTH_UP)
    assert route.agent == "codex"
    assert route.reason == "default for code tasks in the game type"


def test_auto_uses_routing_yaml_when_the_type_has_no_default():
    route = pick_agent("auto", "docs", GAME, ROUTING, BOTH_UP)
    assert route.agent == "codex"
    assert route.reason == "default for docs tasks in routing.yaml"


def test_a_task_type_with_no_default_anywhere_uses_the_fallback_order():
    route = pick_agent("auto", "other", GAME, ROUTING, BOTH_UP)
    assert route.agent == "claude_code"
    assert route.reason == "fallback in routing.yaml"


def test_an_unavailable_agent_falls_back_and_says_why():
    health = {"claude_code": True, "codex": False}
    route = pick_agent("codex", "code", GAME, ROUTING, health)
    assert route.agent == "claude_code"
    assert route.reason == "default for code tasks in routing.yaml"
    assert route.skipped == ["codex (chosen on the task) is unavailable"]


def test_an_agent_without_an_adapter_is_skipped():
    route = pick_agent("auto", "images", GAME, ROUTING, BOTH_UP)
    assert route.agent == "claude_code"
    assert route.skipped == ["comfyui (default for images tasks in the game type) has no adapter"]


def test_no_agent_available_returns_none_with_everyone_skipped_once():
    health = {"claude_code": False, "codex": False}
    route = pick_agent("auto", "code", GAME, ROUTING, health)
    assert route.agent is None
    assert route.reason == "no agent is available"
    assert len(route.skipped) == 2


def test_load_routing_tolerates_a_missing_or_empty_file(tmp_path):
    empty = tmp_path / "routing.yaml"
    empty.write_text("# nothing yet\n", encoding="utf-8")
    for path in (empty, tmp_path / "missing.yaml"):
        assert load_routing(path) == {"defaults": {}, "fallback": []}


def test_the_shipped_routing_file_covers_every_task_type():
    routing = load_routing(ROOT / "config" / "routing.yaml")
    assert set(routing["defaults"]) == set(TASK_TYPES)
    assert routing["fallback"]
