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
        assert load_routing(path) == {"defaults": {}, "fallback": [], "quota_reserve": 0.1,
                                      "plan_spread": 0.05, "rest_minutes": 60}


def test_the_shipped_routing_file_covers_every_task_type():
    routing = load_routing(ROOT / "config" / "routing.yaml")
    assert set(routing["defaults"]) == set(TASK_TYPES)
    assert routing["fallback"]


QUOTA_ROUTING = ROUTING | {"quota_reserve": 0.1}


def test_auto_skips_an_agent_low_on_quota_and_says_why():
    route = pick_agent("auto", "code", GAME, QUOTA_ROUTING, BOTH_UP, {"codex": ("5h", 0.93)})
    assert route.agent == "claude_code"
    assert route.skipped == ["codex (default for code tasks in the game type) has 93% of its 5h quota used"]


def test_an_agent_under_the_reserve_or_without_a_reading_still_runs():
    quota = {"codex": ("week", 0.89), "claude_code": ("5h", 0.89)}
    assert pick_agent("auto", "code", GAME, QUOTA_ROUTING, BOTH_UP, quota).agent == "codex"
    assert pick_agent("auto", "code", GAME, QUOTA_ROUTING, BOTH_UP, {}).agent == "codex"


# --- most quota left (v0.4 W1) ----------------------------------------------------------

THREE_UP = {"claude_code": True, "codex": True, "gemini": True, "ollama": True}
THREE = {"defaults": {"code": "claude_code"}, "fallback": ["claude_code", "codex", "gemini"],
         "quota_reserve": 0.1, "plan_spread": 0.05}


def test_auto_picks_the_agent_with_the_most_quota_left_and_says_so():
    quota = {"codex": ("5h", 0.45), "claude_code": ("week", 0.60), "gemini": ("day", 0.20)}
    route = pick_agent("auto", "code", GAME, THREE, THREE_UP, quota)
    assert route.agent == "gemini"
    assert route.reason == "most quota left: gemini 20%, codex 45%, claude_code 60%"


def test_an_unknown_quota_counts_as_half_used():
    quota = {"codex": ("5h", 0.55), "claude_code": ("week", 0.40)}
    route = pick_agent("auto", "code", GAME, THREE, THREE_UP, quota)
    assert route.agent == "claude_code"
    assert route.reason == "most quota left: claude_code 40%, gemini ~50% (unknown), codex 55%"


def test_steps_already_given_in_a_plan_count_against_an_agent():
    quota = {"codex": ("5h", 0.30), "claude_code": ("week", 0.40), "gemini": ("day", 0.40)}
    assert pick_agent("auto", "code", GAME, THREE, THREE_UP, quota, {"codex": 1}).agent == "codex"
    route = pick_agent("auto", "code", GAME, THREE, THREE_UP, quota, {"codex": 3})
    assert route.agent == "claude_code"            # 30% + 3 x 5% = 45% > 40%; tie with gemini, order wins
    assert "codex 30% +3 steps in this plan" in route.reason


def test_equal_scores_keep_the_default_order_and_its_reason():
    route = pick_agent("auto", "code", GAME, THREE, THREE_UP, {})
    assert route.agent == "codex"
    assert route.reason == "default for code tasks in the game type"


def test_ollama_is_never_a_candidate_unless_listed():
    route = pick_agent("auto", "code", GAME, THREE, THREE_UP, {"codex": ("5h", 0.5), "claude_code": ("5h", 0.5),
                                                               "gemini": ("5h", 0.5)})
    assert route.agent != "ollama"


def test_a_chosen_agent_runs_even_with_less_quota_left():
    quota = {"codex": ("5h", 0.80), "gemini": ("day", 0.10)}
    route = pick_agent("codex", "code", GAME, THREE, THREE_UP, quota)
    assert (route.agent, route.reason) == ("codex", "chosen on the task")


def test_plan_spread_is_read_from_routing_yaml_with_a_safe_default(tmp_path):
    path = tmp_path / "routing.yaml"
    for text, expected in (("plan_spread: 0.2\n", 0.2), ("plan_spread: lots\n", 0.05), ("", 0.05)):
        path.write_text(text, encoding="utf-8")
        assert load_routing(path)["plan_spread"] == expected


def test_an_agent_chosen_on_the_task_runs_even_when_low():
    route = pick_agent("codex", "code", GAME, QUOTA_ROUTING, BOTH_UP, {"codex": ("5h", 0.95)})
    assert route.agent == "codex"
    assert route.reason == "chosen on the task, though 95% of its 5h quota used"


def test_when_every_available_agent_is_low_the_least_used_runs():
    quota = {"codex": ("5h", 0.97), "claude_code": ("week", 0.92)}
    route = pick_agent("auto", "code", GAME, QUOTA_ROUTING, BOTH_UP, quota)
    assert route.agent == "claude_code"
    assert "least used" in route.reason
    assert len(route.skipped) == 2


def test_quota_reserve_is_read_from_routing_yaml_with_a_safe_default(tmp_path):
    path = tmp_path / "routing.yaml"
    for text, expected in (("quota_reserve: 0.25\n", 0.25), ("quota_reserve: 0\n", 0.0),
                           ("quota_reserve: lots\n", 0.1), ("quota_reserve: 2\n", 0.1), ("", 0.1)):
        path.write_text(text, encoding="utf-8")
        assert load_routing(path)["quota_reserve"] == expected


# --- resting after a usage-limit reply (v0.4) ---------------------------------------------

def test_a_resting_agent_is_passed_over_even_with_the_most_quota_left():
    quota = {"claude_code": ("5h", 0.10), "codex": ("5h", 0.60)}
    route = pick_agent("auto", "code", GAME, THREE, THREE_UP, quota, resting={"claude_code": "14:40"})
    assert route.agent in ("codex", "gemini")
    assert any("claude_code" in s and "resting until 14:40" in s for s in route.skipped)


def test_a_resting_agent_still_runs_when_chosen_on_the_task():
    route = pick_agent("claude_code", "code", GAME, THREE, THREE_UP, resting={"claude_code": "14:40"})
    assert route.agent == "claude_code"
    assert "resting until 14:40" in route.reason


def test_when_every_agent_rests_nothing_runs_and_it_says_why():
    resting = {"claude_code": "14:40", "codex": "14:40", "gemini": "15:00"}
    route = pick_agent("auto", "code", GAME, THREE, THREE_UP, resting=resting)
    assert route.agent is None
    assert "usage limit" in route.reason
