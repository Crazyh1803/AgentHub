import dataclasses

import pytest

from app.planner import (BLOCKED, DROPPED, FINAL_NOTE, FINAL_TITLE, MOVED, OK, PlanError, check_plan,
                         parse_plan, planner_brief)
from app.plans import raw_steps

HEALTH = {"comfyui": True, "blender": True, "printer": False}
DRIVERS = {"comfyui": ["hub", "claude_code"], "blender": ["hub"], "printer": ["hub"]}


def check(raw, ollama=True, **kwargs):
    return check_plan(raw, HEALTH, DRIVERS, ollama, **kwargs)


def test_a_good_plan_passes_as_written():
    steps = check([
        {"title": "Crop sprites", "worker": "comfyui", "input": "prompt=five crops\ncount=5",
         "reason": "images are free in ComfyUI"},
        {"title": "Shop text", "worker": "ollama", "input": "Write 5 item names", "file": "notes/shop.md"},
        {"title": "Shop screen", "worker": "agent", "task_type": "code", "after": [1, 2]},
    ])
    assert [s.verdict for s in steps] == [OK, OK, OK, OK]
    assert [s.worker for s in steps] == ["comfyui", "ollama", "agent", "agent"]    # + the hub's review
    assert steps[2].after == (1, 2)
    assert steps[2].task_type == "code"
    assert steps[1].file == "notes/shop.md"


@pytest.mark.parametrize(("value", "expected"), [("true", True), ('"true"', False), ("1", False)])
def test_only_json_true_requests_a_step_check_and_raw_steps_keeps_it(value, expected):
    step = check(parse_plan(f'[{{"title": "Shop text", "worker": "ollama", "check": {value}}}]'))[0]
    assert step.check is expected
    assert raw_steps({"steps": [dataclasses.asdict(step) | {"status": "pending"}]})[0]["check"] is expected


def test_a_step_with_no_worker_goes_to_an_agent_and_unknown_task_types_are_other():
    step = check([{"title": "Game loop", "task_type": "gameplay"}])[0]
    assert (step.worker, step.verdict, step.task_type) == ("agent", OK, "other")


def test_an_unknown_tool_is_moved_to_an_agent_and_says_why():
    step = check([{"title": "Model", "worker": "maya", "input": "x=1"}])[0]
    assert step.worker == "agent"
    assert step.verdict == MOVED
    assert step.note == "suggested maya, but there is no tool called maya"


def test_bad_tool_input_is_moved_to_an_agent():
    step = check([{"title": "Sprites", "worker": "comfyui", "input": "a crate on white"}])[0]
    assert step.verdict == MOVED
    assert "bad input for comfyui: Line 1 is not name=value" in step.note


def test_a_tool_that_cannot_run_now_is_blocked_not_moved():
    step = check([{"title": "Print it", "worker": "printer"}])[0]
    assert step.worker == "printer"
    assert step.verdict == BLOCKED
    assert "printer is unavailable" in step.note


def test_a_tool_the_hub_may_not_drive_is_blocked():
    steps = check_plan([{"title": "Sprites", "worker": "comfyui", "input": "prompt=x"}],
                       HEALTH, {"comfyui": ["claude_code"]}, True)
    assert steps[0].verdict == BLOCKED
    assert "can_drive" in steps[0].note


def test_ollama_down_blocks_the_step_and_offers_an_agent():
    step = check([{"title": "Item names", "worker": "ollama"}], ollama=False)[0]
    assert step.worker == "ollama"
    assert step.verdict == BLOCKED
    assert "give this step to an agent (uses tokens)" in step.note


@pytest.mark.parametrize("path", ["../outside.md", "/etc/x", "C:/x.md", "notes/../../x"])
def test_a_qwen_step_may_only_write_inside_the_project(path):
    step = check([{"title": "Text", "worker": "ollama", "file": path}])[0]
    assert step.verdict == MOVED
    assert "inside the project" in step.note


def test_a_step_with_no_title_is_dropped_and_steps_stop_waiting_for_it():
    steps = check([{"title": ""}, {"title": "Build", "after": [1]}])
    assert steps[0].verdict == DROPPED
    assert steps[1].after == ()


def test_a_duplicate_is_dropped_and_its_dependants_wait_for_the_first():
    steps = check([
        {"title": "Crate texture", "worker": "comfyui", "input": "prompt=crate"},
        {"title": "crate texture", "worker": "comfyui", "input": "prompt=crate"},
        {"title": "Crate model", "after": [2]},
    ])
    assert steps[1].verdict == DROPPED
    assert steps[1].note == "same as step 1"
    assert steps[2].after == (1,)


def test_after_ignores_itself_missing_steps_and_repeats():
    step = check([{"title": "A"}, {"title": "B", "after": [2, 9, 1, 1, "x", True]}])[1]
    assert step.after == (1,)


def test_after_may_be_a_single_number():
    assert check([{"title": "A"}, {"title": "B", "after": 1}])[1].after == (1,)


def test_a_loop_is_refused():
    with pytest.raises(PlanError, match="loop: 1 -> 3 -> 2 -> 1|loop: 1 -> 2 -> 3 -> 1"):
        check([{"title": "A", "after": [3]}, {"title": "B", "after": [1]}, {"title": "C", "after": [2]}])


def test_more_than_the_limit_is_refused_with_a_hint_to_split():
    with pytest.raises(PlanError, match="13 steps; the most is 12. Split this into milestones"):
        check([{"title": f"Step {n}"} for n in range(13)])
    steps = check([{"title": f"Step {n}"} for n in range(12)])
    assert len(steps) == 13 and steps[-1].final          # the hub's review doesn't count
    assert len(check(raw_steps({"steps": [dataclasses.asdict(s) | {"status": "pending"} for s in steps]}))) == 13


# --- the independent review (v0.4 W2) --------------------------------------------------

def test_a_plan_with_agent_steps_gets_one_final_review_after_all_of_them():
    steps = check([
        {"title": "Crop sprites", "worker": "comfyui", "input": "prompt=crops"},
        {"title": "Farm code", "worker": "agent", "task_type": "code"},
        {"title": "Shop code", "worker": "agent", "task_type": "code", "after": [2]},
    ])
    final = steps[-1]
    assert (final.number, final.title, final.task_type, final.final) == (4, FINAL_TITLE, "review", True)
    assert final.after == (2, 3)
    assert final.note == FINAL_NOTE


def test_no_agent_steps_means_no_review_and_a_stale_one_is_dropped():
    assert len(check([{"title": "Crop sprites", "worker": "comfyui", "input": "prompt=crops"}])) == 1
    steps = check([{"title": "Crop sprites", "worker": "comfyui", "input": "prompt=crops"},
                   {"title": FINAL_TITLE, "worker": "agent", "task_type": "review", "final": True}])
    assert steps[1].verdict == DROPPED


def test_a_review_that_already_waits_for_every_agent_step_counts():
    steps = check([
        {"title": "Farm code", "worker": "agent", "task_type": "code"},
        {"title": "Review it", "worker": "agent", "task_type": "review", "after": [1]},
    ])
    assert len(steps) == 2 and steps[1].final
    partial = check([
        {"title": "Farm code", "worker": "agent", "task_type": "code"},
        {"title": "Review the farm", "worker": "agent", "task_type": "review", "after": [1]},
        {"title": "Shop code", "worker": "agent", "task_type": "code"},
    ])
    assert len(partial) == 4 and partial[3].final and partial[3].after == (1, 2, 3)


def test_the_final_review_follows_new_steps_and_only_one_is_kept():
    steps = check([
        {"title": "Farm code", "worker": "agent", "task_type": "code"},
        {"title": FINAL_TITLE, "worker": "agent", "task_type": "review", "after": [1], "final": True},
        {"title": "Shop code", "worker": "agent", "task_type": "code"},
        {"title": "Another", "worker": "comfyui", "task_type": "review", "final": True, "input": "prompt=x"},
    ])
    assert steps[1].verdict == DROPPED and "one independent review" in steps[1].note
    assert steps[3].final and steps[3].worker == "agent" and steps[3].after == (1, 3)


def test_the_planner_is_told_the_hub_adds_the_review():
    assert "the hub adds one itself" in planner_brief("x", {"name": "Farm"}, {}, (), 12)


def test_parse_plan_reads_a_list_an_object_or_a_fenced_answer():
    assert parse_plan('[{"title": "A"}]') == [{"title": "A"}]
    assert parse_plan('{"steps": [{"title": "A"}]}') == [{"title": "A"}]
    assert parse_plan('```json\n[{"title": "A"}]\n```') == [{"title": "A"}]


@pytest.mark.parametrize("text, message", [
    ("Here is your plan: 1. make sprites", "not valid JSON"),
    ("[]", "non-empty list"),
    ('{"plan": []}', "non-empty list"),
    ('["make sprites"]', "must be an object"),
])
def test_parse_plan_refuses_what_it_cannot_use(text, message):
    with pytest.raises(PlanError, match=message):
        parse_plan(text)


# Keyword rules (v0.4 step 2)

from app.planner import Rule, load_config, suggest_worker  # noqa: E402
from app.settings import ROOT  # noqa: E402

RULES = [Rule("comfyui", ("sprite", "concept art")), Rule("ollama", ("item list",)), Rule("agent", ("code",))]


@pytest.mark.parametrize("text, expected", [
    ("Crop Sprite sheet", ("comfyui", "sprite")),
    ("Concept art for the shop", ("comfyui", "concept art")),
    ("Shop item list", ("ollama", "item list")),
    ("Write the save code", ("agent", "code")),
    ("Spritesheet packer", None),           # whole words only
    ("Barcode scanner", None),
])
def test_suggest_worker_matches_whole_words_first_rule_first(text, expected):
    assert suggest_worker(text, RULES) == expected


def test_a_step_with_no_worker_gets_the_rule_s_worker():
    step = check([{"title": "Crop sprite sheet", "input": "prompt=crops"}], rules=RULES)[0]
    assert (step.worker, step.verdict) == ("comfyui", OK)


def test_an_agent_step_that_matches_a_free_worker_gets_a_hint_but_stays():
    step = check([{"title": "Crop sprite sheet", "worker": "agent"}], rules=RULES)[0]
    assert step.worker == "agent"
    assert step.hint == '"sprite" usually goes to comfyui, which costs no tokens'


def test_no_hint_when_the_rule_says_agent():
    assert check([{"title": "Game code", "worker": "agent"}], rules=RULES)[0].hint == ""


def test_the_shipped_config_loads_with_type_rules_first(tmp_path):
    config = load_config(ROOT / "config" / "planner.yaml")
    assert config.max_steps == 12
    assert config.task_type in ("code", "review", "docs", "other")
    assert config.models.get("claude_code") == "haiku"
    workers = [rule.worker for rule in config.rules_for("3d-print")]
    assert workers[:2] == ["openscad", "creality_print"]
    assert "comfyui" in workers
    assert suggest_worker("Slice the bracket", config.rules_for("3d-print")) == ("creality_print", "slice")


def test_a_missing_or_broken_config_gives_defaults(tmp_path):
    assert load_config(tmp_path / "nope.yaml").max_steps == 12
    bad = tmp_path / "bad.yaml"
    bad.write_text("max_plan_steps: lots\nrules: [1, 2]\nplanner_task_type: dance\n", encoding="utf-8")
    config = load_config(bad)
    assert (config.max_steps, config.task_type, config.rules) == (12, "docs", {})


def test_the_brief_gives_the_3d_recipe_when_the_tools_are_there():
    from app.planner import planner_brief
    workers = {"comfyui": "images", "model3d": "image to 3D", "mesh_finish": "game model"}
    brief = planner_brief("A barn", {"name": "Farm"}, workers, [], 12)
    assert "## Recipe: a 3D model with no agent" in brief
    assert "image=assets/concepts/<model>.png" in brief
    assert "Recipe" not in planner_brief("A barn", {"name": "Farm"}, {"comfyui": "images"}, [], 12)


def test_the_brief_gives_the_exact_size_recipe_only_with_sculta():
    from app.planner import planner_brief
    brief = planner_brief("A shelf bracket", {"name": "Shelf"}, {"sculta": "exact-size parts"}, [], 12)
    assert "## Recipe: an exact-size part" in brief
    assert "sculta: file=sculta/<part>.sculta (after step 1)" in brief
    assert "Don't run mesh_finish" in brief
    assert "the same file= and format=" in brief
    assert "exact-size part" not in planner_brief("A shelf bracket", {"name": "Shelf"},
                                                  {"openscad": "stl"}, [], 12)


def test_the_brief_adds_collision_hulls_and_the_size_rule_with_hullyeah():
    from app.planner import planner_brief
    workers = {"model3d": "raw meshes", "mesh_finish": "blender", "hullyeah": "hulls"}
    brief = planner_brief("A troll for the arena", {"name": "Arena"}, workers, [], 12)
    assert "4. For a 3D game: hullyeah, input two lines, mode=collision and\n" \
           "   file=assets/models/<model>.glb (after step 3)" in brief
    assert "refuses a bigger mesh in either mode" in brief
    assert "## hullyeah: full mode only for small raw meshes" in brief
    without = planner_brief("A troll", {"name": "Arena"}, {"model3d": "m", "mesh_finish": "b"}, [], 12)
    assert "hullyeah" not in without


def test_game_projects_offer_hullyeah():
    import yaml
    project_type = yaml.safe_load((ROOT / "types" / "game.yaml").read_text(encoding="utf-8"))
    assert "hullyeah" in project_type["tools"]


def test_game_and_3d_print_projects_offer_sculta():
    import yaml
    for kind in ("game", "3d-print"):
        project_type = yaml.safe_load((ROOT / "types" / f"{kind}.yaml").read_text(encoding="utf-8"))
        assert "sculta" in project_type["tools"]


def test_the_shipped_rules_send_3d_models_and_directional_sprites_to_tools():
    config = load_config(ROOT / "config" / "planner.yaml")
    rules = config.rules_for("game")
    assert suggest_worker("Barn 3D model", rules)[0] == "model3d"
    assert suggest_worker("Farmer directional sprites", rules)[0] == "sprites"
    assert suggest_worker("Crop sprite", rules)[0] == "comfyui"


def test_the_brief_gives_the_digital_dan_recipe_only_with_both_recipes():
    from app.planner import planner_brief
    workers = {"dan_voice": "voice takes", "dan_video": "video", "ollama": "text"}
    brief = planner_brief("A teaser", {"name": "Social"}, workers, [], 12)
    assert "## Recipe: a Digital Dan video" in brief
    assert "dan_video: script=posts/<date>-<slug>/script.yaml" in brief
    assert "must be unique" in brief
    assert "Digital Dan" not in planner_brief("A teaser", {"name": "Social"}, {"dan_voice": "voice"}, [], 12)


@pytest.mark.parametrize("text, worker", [
    ("Render the Digital Dan video", "dan_video"),
    ("Make the Digital Dan teaser", "dan_video"),
    ("Record the voice lines", "dan_voice"),
    ("Render the video", None),              # too broad to mean Digital Dan
])
def test_the_social_rules_route_digital_dan_steps(text, worker):
    found = suggest_worker(text, load_config(ROOT / "config" / "planner.yaml").rules_for("social"))
    assert (found[0] if found else None) == worker


def test_the_shipped_dan_recipes_load_with_their_args(tmp_path):
    from app.tools.recipe import load_recipes
    recipes = load_recipes(ROOT / "config" / "recipes.yaml")
    assert {"dan_voice", "dan_video"} <= set(recipes)
    (tmp_path / "s.yaml").write_text("name: x", encoding="utf-8")
    voice, video = recipes["dan_voice"], recipes["dan_video"]

    def args(recipe, **params):
        return recipe.build_args(recipe.values(params, tmp_path), tmp_path)

    plain = args(voice, script="s.yaml")
    assert plain[-5:] == ["--seed", "7", "--device", "cpu", "--no-lock"]
    assert "--lines" not in plain and plain[plain.index("--seed") + 1] == "7"
    assert args(voice, script="s.yaml", lines="4")[-2:] == ["--lines", "4"]
    rendered = args(video, script="s.yaml")
    assert "--overwrite" in rendered and "--out" not in rendered


def test_a_rule_group_that_isnt_a_list_is_skipped(tmp_path):
    path = tmp_path / "planner.yaml"
    path.write_text("rules:\n  default: 1\n  social: [{worker: dan_video, words: [dan video]}]\n", encoding="utf-8")
    config = load_config(path)
    assert config.rules["default"] == [] and config.rules["social"][0].worker == "dan_video"


def test_a_config_that_isnt_utf8_gives_defaults(tmp_path):
    path = tmp_path / "planner.yaml"
    path.write_bytes(b"max_plan_steps: 5\nrules: {social: [{worker: x, words: [caf\xe9]}]}\n")
    assert load_config(path).rules == {}


CAPS = {"image_generation": ("blender", "comfyui"), "printing": ("printer",), "video_generation": ()}


def test_a_needs_step_with_no_tool_gets_the_needs_verdict_not_an_agent():
    from app.planner import NEEDS, NO_WORKER
    steps = check([{"title": "Trailer", "needs": "Video generation", "after": []},
                   {"title": "Post it", "worker": "agent", "task_type": "docs", "after": [1]}],
                  capabilities=CAPS)
    assert (steps[0].worker, steps[0].verdict, steps[0].needs) == (NO_WORKER, NEEDS, "video_generation")
    assert "nothing here can do it" in steps[0].note
    assert steps[2].final and steps[2].after == (2,)      # the hub's review doesn't count it as agent work


def test_a_needs_step_gets_the_first_tool_that_is_up_and_hub_run():
    health = HEALTH | {"blender": False}
    step = check_plan([{"title": "Concept", "needs": "image_generation", "input": "prompt=a barn"}],
                      health, DRIVERS, True, capabilities=CAPS)[0]
    assert (step.worker, step.verdict) == ("comfyui", OK)


def test_a_needs_step_whose_tool_is_down_is_blocked_with_the_reason():
    step = check([{"title": "Print", "needs": "printing"}], capabilities=CAPS)[0]
    assert (step.worker, step.verdict) == ("printer", BLOCKED)


def test_a_tool_the_hub_may_not_run_doesnt_count():
    from app.planner import NEEDS
    drivers = DRIVERS | {"comfyui": ["claude_code"], "blender": []}
    step = check_plan([{"title": "Concept", "needs": "image_generation"}], HEALTH, drivers, True,
                      capabilities=CAPS)[0]
    assert step.verdict == NEEDS


def test_an_unknown_capability_says_so_and_a_worker_picked_by_hand_wins():
    from app.planner import NEEDS
    step = check([{"title": "Song", "needs": "music"}], capabilities=CAPS)[0]
    assert step.verdict == NEEDS and "music is not a capability" in step.note
    step = check([{"title": "Song", "needs": "music", "worker": "agent", "task_type": "docs"}],
                 capabilities=CAPS)[0]
    assert (step.worker, step.verdict, step.needs) == ("agent", OK, "music")


def test_the_brief_lists_the_capabilities_and_the_format_has_needs():
    from app.planner import planner_brief
    brief = planner_brief("A trailer", {"name": "Farm"}, {}, [], 12, capabilities=["video_generation", "music"])
    assert "## What no agent can do" in brief
    assert 'set "needs" to one of: video_generation, music.' in brief
    assert '"needs":' in brief
    assert "set \"needs\"" not in planner_brief("A trailer", {"name": "Farm"}, {}, [], 12)


def test_the_shipped_config_has_capabilities():
    config = load_config(ROOT / "config" / "planner.yaml")
    assert config.capabilities["image_generation"] == ("comfyui",)
    assert config.capabilities["video_generation"] == ()


def test_a_needs_step_is_blocked_not_moved_when_its_check_fails():
    step = check([{"title": "Concept", "needs": "image_generation", "input": "a barn at dusk"}],
                 capabilities=CAPS)[0]
    assert (step.worker, step.verdict) == ("blender", BLOCKED)
    assert "bad input for blender" in step.note
    gone = check([{"title": "Concept", "needs": "image_generation", "worker": "maya"}], capabilities=CAPS)[0]
    assert (gone.worker, gone.verdict) == ("maya", BLOCKED)
    qwen = check([{"title": "Notes", "needs": "speech", "worker": "ollama", "file": "C:/x.md"}],
                 capabilities=CAPS)[0]
    assert (qwen.worker, qwen.verdict) == ("ollama", BLOCKED)


def test_a_step_keeps_its_tool_when_it_goes_down_and_the_note_names_another():
    health = HEALTH | {"blender": False}
    saved = {"title": "Concept", "needs": "image_generation", "worker": "blender", "input": "make=barn"}
    step = check_plan([saved], health, DRIVERS, True, capabilities=CAPS)[0]
    assert (step.worker, step.verdict) == ("blender", BLOCKED)
    assert "or pick comfyui on the plan page and check its input" in step.note


def test_unresolved_steps_that_need_different_things_are_not_duplicates():
    from app.planner import NEEDS
    steps = check([{"title": "Clip", "needs": "video_generation"}, {"title": "Clip", "needs": "music"}],
                  capabilities=CAPS)
    assert [s.verdict for s in steps] == [NEEDS, NEEDS]


def test_the_brief_says_the_hub_marks_picture_steps_for_a_check():
    brief = planner_brief("A barn", {"name": "Farm"}, {}, (), 12)
    assert "the hub marks those itself" in " ".join(brief.split())


def test_the_brief_says_how_to_start_from_existing_art_only_with_comfyui():
    brief = " ".join(planner_brief("Rex walks", {"name": "Fight"}, {"comfyui": "images"}, (), 12).split())
    assert "workflow=z-image-turbo-img2img" in brief and "image=step:N" in brief
    assert "Pictures that must match" not in planner_brief("Rex walks", {"name": "Fight"}, {}, (), 12)
