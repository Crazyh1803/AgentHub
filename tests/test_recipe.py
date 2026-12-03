import sys
from pathlib import Path

import pytest
import yaml

from app.mcp_server import tools_for
from app.tools import can_drive, help_text, load_tools, reload_recipes, timeout_s
from app.tools.base import EXIT_BAD_INPUT, ParamError
from app.tools.recipe import Recipe, entry_problem, load_recipes

# A tiny program: writes its arguments to the file named by --out.
WRITER = "import sys, pathlib; a = sys.argv[1:]; pathlib.Path(a[a.index('--out') + 1]).write_text(' '.join(a))"

ENTRY = {
    "about": "Writes its arguments to a file.",
    "executable": sys.executable,
    "args": ["-c", WRITER, "--in", "{file}", "--out", "{out}", ["--seed", "{seed}"]],
    "params": {
        "file": {"file": [".txt"], "required": True},
        "out": {"folder": True, "default": "{file_dir}/made.txt"},
        "seed": {"int": [0, 99]},
        "mode": {"choice": ["fast", "slow"], "default": "fast"},
    },
    "heavy_job": "voice",
    "run_timeout_minutes": 2,
    "can_drive": ["hub", "claude_code"],
}


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "project"
    (folder / "posts").mkdir(parents=True)
    (folder / "posts" / "line.txt").write_text("hello", encoding="utf-8")
    return folder


@pytest.fixture
def config(tmp_path):
    """A config folder with an empty capabilities.yaml and one recipe."""
    folder = tmp_path / "config"
    folder.mkdir()
    (folder / "capabilities.yaml").write_text("{}\n", encoding="utf-8")
    (folder / "recipes.yaml").write_text(dump({"writer": ENTRY}), encoding="utf-8")
    return folder / "capabilities.yaml"


def dump(data) -> str:
    return yaml.safe_dump(data, sort_keys=False)       # params keep their order


def recipe(**changes) -> Recipe:
    return Recipe("writer", {**ENTRY, **changes})


def test_values_fill_defaults_and_folders(project):
    values = recipe().values({"file": "posts/line.txt"}, project)
    assert values["file"] == "posts/line.txt"
    assert values["file_dir"] == "posts"
    assert values["out"] == "posts/made.txt"
    assert values["seed"] == ""
    assert values["mode"] == "fast"


def test_an_empty_group_is_left_out_and_a_given_one_kept(project):
    tool = recipe()
    assert "--seed" not in tool.commands({"file": "posts/line.txt"}, project)[0]
    args = tool.commands({"file": "posts/line.txt", "seed": "7"}, project)[0]
    assert args[-2:] == ["--seed", "7"]


@pytest.mark.parametrize("params, message", [
    ({}, "needs file="),
    ({"file": "posts/line.txt", "colour": "red"}, "has no parameter colour"),
    ({"file": "posts/missing.txt"}, "does not exist"),
    ({"file": "posts"}, "must be a .txt file"),
    ({"file": "../outside.txt"}, "inside the project"),
    ({"file": "posts/line.txt", "out": "../../elsewhere"}, "inside the project"),
    ({"file": "posts/line.txt", "seed": "100"}, "0 to 99"),
    ({"file": "posts/line.txt", "seed": "seven"}, "not a whole number"),
    ({"file": "posts/line.txt", "mode": "medium"}, "pick one of fast, slow"),
])
def test_bad_values_are_refused(project, params, message):
    with pytest.raises(ParamError, match=message):
        recipe().commands(params, project)


def test_a_lone_argument_with_no_value_is_refused(project):
    tool = recipe(args=["--seed", "{seed}"])
    with pytest.raises(ParamError, match="needs seed="):
        tool.commands({"file": "posts/line.txt"}, project)


def test_values_go_in_one_argument_each(project):
    (project / "posts" / "a b; rm -rf.txt").write_text("x", encoding="utf-8")
    args = recipe().commands({"file": "posts/a b; rm -rf.txt"}, project)[0]
    assert "posts/a b; rm -rf.txt" in args


def test_project_placeholder(project):
    args = recipe(args=["{project}/tools/run.py"]).commands({"file": "posts/line.txt"}, project)[0]
    assert args == [f"{project.resolve().as_posix()}/tools/run.py"]


def test_run_end_to_end(project):
    result = recipe().run("file=posts/line.txt\nseed=3", project)
    assert result.exit_code == 0, result.stderr
    made = (project / "posts" / "made.txt").read_text()
    assert "--in posts/line.txt" in made and "--seed 3" in made
    assert "--seed 3" in result.command


def test_bad_input_runs_nothing(project):
    result = recipe().run("file=posts/missing.txt", project)
    assert result.exit_code == EXIT_BAD_INPUT
    assert not (project / "posts" / "made.txt").exists()


def test_settings_from_the_entry():
    tool = recipe()
    assert tool.heavy_job == "voice"
    assert tool.run_timeout_s == 120
    assert tool.hub_only is False
    assert recipe(hub_only=True).hub_only is True


def test_available():
    assert recipe().available()
    assert not recipe(executable="C:/no/such/program.exe").available()
    assert not recipe(executable="no-such-program-on-path").available()
    assert recipe(check=["--version"]).available()


def test_help_text_lists_the_parameters():
    text = recipe().help_text()
    assert text.startswith("Writes its arguments to a file.")
    assert "- file: a .txt file in the project; required" in text
    assert "- seed: a whole number, 0 to 99" in text
    assert "- mode: one of fast, slow; default fast" in text


@pytest.mark.parametrize("name, entry, problem", [
    ("Writer", ENTRY, "lower case"),
    ("writer", {**ENTRY, "executable": ""}, "no executable"),
    ("writer", {**ENTRY, "executable": "{project}/x.exe"}, "can't use placeholders"),
    ("writer", {**ENTRY, "args": "--in {file}"}, "args must be a list"),
    ("writer", {**ENTRY, "args": ["{nope}"]}, "unknown placeholder {nope}"),
    ("writer", {**ENTRY, "params": {"x": {"int": [0, 1], "text": True}}}, "exactly one of"),
    ("writer", {**ENTRY, "params": {"x": {"int": 5}}}, "int needs [low, high]"),
    ("writer", {**ENTRY, "params": {"x": {"choice": []}}}, "choice needs a list"),
])
def test_bad_entries_are_named(name, entry, problem):
    assert problem in entry_problem(name, entry)


def test_load_skips_bad_entries(tmp_path):
    path = tmp_path / "recipes.yaml"
    path.write_text(dump({"writer": ENTRY, "broken": {"args": []}}), encoding="utf-8")
    assert list(load_recipes(path)) == ["writer"]
    assert load_recipes(tmp_path / "missing.yaml") == {}
    path.write_text("# only comments\n", encoding="utf-8")
    assert load_recipes(path) == {}


def test_load_tools_includes_recipes(config):
    tools = load_tools(config)
    assert isinstance(tools["writer"], Recipe)
    assert "comfyui" in tools                       # the Python tools are still there
    assert can_drive("writer", config) == ["hub", "claude_code"]
    assert timeout_s("writer", config) == 120
    assert help_text(tools["writer"]).startswith("Writes its arguments")
    assert "ComfyUI" in help_text(tools["comfyui"])  # a Python tool's docstring


def test_capabilities_yaml_wins_over_the_recipe(config):
    config.write_text(dump({"writer": {"can_drive": ["hub"], "run_timeout_minutes": 5}}),
                      encoding="utf-8")
    assert can_drive("writer", config) == ["hub"]
    assert timeout_s("writer", config) == 300


def test_a_recipe_never_replaces_a_python_tool(config):
    (config.parent / "recipes.yaml").write_text(dump({"comfyui": ENTRY}), encoding="utf-8")
    assert not isinstance(load_tools(config)["comfyui"], Recipe)


def test_no_recipes_file_changes_nothing(config):
    (config.parent / "recipes.yaml").unlink()
    tools = load_tools(config)
    assert "writer" not in tools
    assert not any(isinstance(tool, Recipe) for tool in tools.values())


def test_mcp_offers_a_recipe_unless_hub_only(config):
    assert "writer" in tools_for("claude_code", config)
    assert "writer" not in tools_for("codex", config)
    (config.parent / "recipes.yaml").write_text(
        dump({"writer": {**ENTRY, "hub_only": True}}), encoding="utf-8")
    assert "writer" not in tools_for("claude_code", config)


# Review round 1 (Codex, 2026-12-03).

def test_capabilities_overrides_reach_the_tool_itself(config):
    config.write_text(dump({"writer": {"run_timeout_minutes": 5}}), encoding="utf-8")
    assert tools_for("claude_code", config)["writer"].run_timeout_s == 300
    config.write_text(dump({"writer": {"hub_only": True}}), encoding="utf-8")
    assert "writer" not in tools_for("claude_code", config)


def test_a_recipe_with_no_timeout_gets_the_hub_default():
    entry = {key: value for key, value in ENTRY.items() if key != "run_timeout_minutes"}
    assert Recipe("writer", entry).run_timeout_s == 1800


def test_a_file_at_the_project_root(project):
    (project / "line.txt").write_text("x", encoding="utf-8")
    values = recipe().values({"file": "line.txt"}, project)
    assert values["file_dir"] == "."
    assert values["out"] == "made.txt"


def test_recipes_yaml_never_changes_a_python_tool(config):
    (config.parent / "recipes.yaml").write_text(
        dump({"comfyui": {**ENTRY, "can_drive": ["hub", "codex"]}}), encoding="utf-8")
    tool = load_tools(config)["comfyui"]
    assert tool.executable != sys.executable
    assert can_drive("comfyui", config) == []
    assert timeout_s("comfyui", config) == 1800


def test_a_default_may_only_use_parameters_above_it():
    params = {"out": {"folder": True, "default": "{file_dir}/x"}, "file": {"file": [".txt"]}}
    entry = {**ENTRY, "args": ["{file}"], "params": params}
    assert "isn't a parameter listed above it" in entry_problem("writer", entry)


def test_a_nul_character_is_refused(project):
    with pytest.raises(ParamError, match="NUL"):
        recipe().commands({"file": "posts/line.txt", "seed": "1\x00"}, project)


def test_reload_recipes_on_recheck(config):
    tools = load_tools(config)
    (config.parent / "recipes.yaml").write_text(dump({"other": ENTRY}), encoding="utf-8")
    reloaded = reload_recipes(tools, config)
    assert "other" in reloaded and "writer" not in reloaded
    assert reloaded["comfyui"] is tools["comfyui"]          # Python tools kept as they are
    assert "writer" in tools                                 # the old registry is untouched
    assert list(reloaded) == sorted(reloaded)


def test_every_capabilities_override_reaches_the_recipe(config):
    config.write_text(dump({"writer": {"check": ["--version"], "heavy_job": "comfy",
                                       "executable": "C:/no/such.exe"}}), encoding="utf-8")
    tool = load_tools(config)["writer"]
    assert (tool.check_args, tool.heavy_job) == (["--version"], "comfy")
    assert Path(tool.executable) == Path("C:/no/such.exe")
    assert not tool.available()


def test_an_invalid_timeout_override_is_ignored_the_same_everywhere(config):
    config.write_text(dump({"writer": {"run_timeout_minutes": "soon"}}), encoding="utf-8")
    assert timeout_s("writer", config) == 120
    assert load_tools(config)["writer"].run_timeout_s == 120
    assert tools_for("claude_code", config)["writer"].run_timeout_s == 120


@pytest.mark.parametrize("param", ["project", "file_dir", "Out"])
def test_reserved_and_generated_param_names_are_refused(param):
    entry = {**ENTRY, "args": [], "params": {param: {"text": True}}}
    assert "names are lower case" in entry_problem("writer", entry)


def test_mcp_offers_a_recipe_only_where_the_project_type_lists_it(config, project, tmp_path, monkeypatch):
    import app.mcp_server as mcp
    types = tmp_path / "types"
    types.mkdir()
    (types / "social.yaml").write_text("name: social\ntools: [git, writer]\n", encoding="utf-8")
    (types / "game.yaml").write_text("name: game\ntools: [git, comfyui]\n", encoding="utf-8")
    monkeypatch.setattr(mcp, "TYPES_DIR", types)
    kind = {"value": "social"}
    monkeypatch.setattr(mcp, "_project_type", lambda folder: kind["value"])
    assert "writer" in tools_for("claude_code", config, folder=project)
    for other in ("game", None, "../../etc"):
        kind["value"] = other
        assert "writer" not in tools_for("claude_code", config, folder=project)


def test_the_project_type_comes_from_the_hub_database_not_project_yaml(project, tmp_path, monkeypatch):
    import app.mcp_server as mcp
    from types import SimpleNamespace
    from contextlib import closing
    from app.db import connect, init_db
    db = tmp_path / "hub.db"
    with closing(connect(db)) as conn:
        init_db(conn)
        conn.execute("INSERT INTO projects (name, type, path, created_at) VALUES (?, ?, ?, ?)",
                     ("P", "game", str(project), "2026-12-03"))
        conn.commit()
    monkeypatch.setattr(mcp, "load_settings", lambda: SimpleNamespace(db_path=db))
    (project / "project.yaml").write_text("type: social\n", encoding="utf-8")    # edited by an agent
    assert mcp._project_type(project) == "game"
    assert mcp._project_type(tmp_path) is None


@pytest.mark.parametrize("spec", [{"file": True}, {"file": []}, {"file": ["wav"]}, {"file": ".wav"}])
def test_a_file_param_needs_a_suffix_list(spec):
    entry = {**ENTRY, "args": ["{x}"], "params": {"x": spec}}
    assert "file needs a list of suffixes" in entry_problem("writer", entry)
