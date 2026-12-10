from datetime import datetime, timezone

import pytest

from app.adapters.base import make_result
from app.settings import ROOT
from app.tools import load_tools
from app.tools.base import EXIT_BAD_INPUT, ParamError
from app.tools.sculta import NOT_INSTALLED, NOT_MM, Sculta, all_in_mm, script_value, with_overrides

PLATE = 'units("mm")\nwidth = 40  # across X\nplate = box(width, 30, 5, z0=0)\n'


@pytest.fixture
def project(tmp_path):
    (tmp_path / "sculta").mkdir()
    (tmp_path / "sculta" / "plate.sculta").write_text(PLATE, encoding="utf-8")
    return tmp_path


class Installed(Sculta):
    """Sculta as if installed: its entry script is S.mjs."""
    def entry_script(self):
        return "S.mjs"


def test_each_script_exports_a_glb_and_a_preview_for_games(project):
    (project / "sculta" / "lid.sculta").write_text("lid = box(1, 1, 1)\n", encoding="utf-8")

    commands = Installed().commands({}, project)

    assert commands == [
        ["S.mjs", "eval", "--strict", "--out", "assets/models/lid.glb",
         "--render", "assets/previews/lid.png", "sculta/lid.sculta"],
        ["S.mjs", "eval", "--strict", "--out", "assets/models/plate.glb",
         "--render", "assets/previews/plate.png", "sculta/plate.sculta"],
    ]


def test_print_formats_go_to_stl_with_unit_and_scene(project):
    commands = Installed().commands({"format": "3mf", "unit": "mm", "scene": "true"}, project)

    assert commands == [["S.mjs", "eval", "--strict", "--out", "stl/plate.3mf", "--render", "stl/plate.png",
                         "--unit", "mm", "--scene", "sculta/plate.sculta"]]


def test_overrides_run_from_an_edited_copy(project):
    commands = Installed().commands({"width": "55"}, project)
    assert commands[0][-1] == ".sculta-run-*/plate.sculta"


@pytest.mark.parametrize("params, problem", [
    ({"file": "sculta/missing.sculta"}, "does not exist"),
    ({"file": "../outside.sculta"}, "inside the project"),
    ({"format": "fbx"}, "format=fbx"),
    ({"unit": "furlong"}, "unit=furlong"),
    ({"scene": "maybe"}, "scene=maybe"),
    ({"width": "box(1,1,1)"}, "number or"),
    ({"_tmp": "3"}, "not a name"),
    ({"plate": "3"}, "plate is not a plain number"),
])
def test_bad_input_is_refused(project, params, problem):
    with pytest.raises(ParamError, match=problem):
        Installed().commands(params, project)


def test_no_scripts_is_bad_input_and_runs_nothing(tmp_path):
    result = Installed().run("width=40", tmp_path)
    assert result.exit_code == EXIT_BAD_INPUT
    assert "no .sculta files in sculta/" in result.stderr


@pytest.mark.parametrize("value", ["40", "-2.5", ".5", "1e3", "2.5E-2", '"walnut"'])
def test_numbers_and_quoted_text_are_values(value):
    assert script_value("x", value) == value


def test_an_override_replaces_the_scripts_own_line_and_keeps_its_comment():
    edited = with_overrides(PLATE, {"width": "55"})
    assert "width = 55  # across X\n" in edited
    assert "width = 40" not in edited


def test_an_override_the_script_lacks_is_added_at_the_top():
    edited = with_overrides(PLATE, {"depth": "8"})
    assert edited == "depth = 8\n" + PLATE


@pytest.mark.parametrize("source, problem", [
    ("width = 2 * 20\nplate = box(width, 30, 5)\n", "width is not a plain number"),
    ("width = 40\nwidth = width + 5\nplate = box(width, 30, 5)\n", "width is set 2 times"),
    ("width = 40\nlid = box(width, 30, 2)\nwidth = 60\nplate = box(width, 30, 5)\n", "width is set 2 times"),
])
def test_an_override_of_a_computed_or_repeated_number_is_refused(source, problem):
    with pytest.raises(ParamError, match=problem):
        with_overrides(source, {"width": "55"})


def test_a_script_that_is_not_utf8_is_bad_input(project):
    (project / "sculta" / "plate.sculta").write_bytes(b"width = 40 \xff\xfe\n")
    result = Installed().run("width=55", project)
    assert result.exit_code == EXIT_BAD_INPUT
    assert "plate.sculta as UTF-8" in result.stderr


@pytest.mark.parametrize("output, in_mm", [
    ("OK [3ms] parts=1 unit=mm\n- p: size=[1,1,1]", True),
    ("$ a\nOK [3ms] parts=1 unit=mm\n\n$ b\nOK [2ms] parts=2 unit=mm", True),
    ("$ a\nOK [3ms] parts=1 unit=mm\n\n$ b\nOK [2ms] parts=1 unit=in", False),
    ("OK [3ms] parts=1\n- p: size=[1,1,1]", False),        # Sculta's default: metres
    ("", False),
])
def test_stl_needs_every_script_in_mm(output, in_mm):
    assert all_in_mm(output) is in_mm


def test_a_comparison_is_not_an_assignment():
    source = "width = 40\nwidth == 40\n"
    assert with_overrides(source, {"width": "55"}) == "width = 55\nwidth == 40\n"


def test_capabilities_name_the_launcher_and_node_runs_it(tmp_path):
    caps = tmp_path / "capabilities.yaml"
    caps.write_text("sculta:\n  executable: C:/Tools/npm/sculta.cmd\n", encoding="utf-8")
    tool = load_tools(caps)["sculta"]
    assert tool.launcher.replace("\\", "/") == "C:/Tools/npm/sculta.cmd"
    assert tool.executable == "node"
    assert load_tools()["sculta"].launcher == "sculta"


def test_without_sculta_a_run_says_how_to_install_it(project, monkeypatch):
    monkeypatch.setattr(Sculta, "entry_script", lambda self: None)
    result = Sculta().run("", project)
    assert result.exit_code == 127
    assert result.stderr == NOT_INSTALLED
    with pytest.raises(ParamError, match="npm install"):
        Sculta().commands({}, project)


def test_a_run_leaves_other_runs_folders_alone(project, monkeypatch):
    other = project / ".sculta-run"                     # a folder that isn't this run's
    other.mkdir()
    (other / "keep.txt").write_text("mine", encoding="utf-8")
    seen = []
    ran = make_result("sculta", datetime.now(timezone.utc), 0, "OK [1ms] parts=1 unit=mm", "")
    monkeypatch.setattr(Installed, "run_commands",
                        lambda self, commands, workdir, started: seen.append(commands) or ran)

    assert Installed().run("width=55", project) is ran

    edited = project / seen[0][0][-1]
    assert edited.parent.name.startswith(".sculta-run-") and not edited.exists()   # its own, removed
    assert (other / "keep.txt").read_text(encoding="utf-8") == "mine"
    assert seen[0][0][:2] == ["S.mjs", "eval"]


def test_a_setup_failure_is_a_failed_run_not_an_exception(project, monkeypatch):
    def no_disk(*args, **kwargs):
        raise OSError("disk full")
    monkeypatch.setattr("app.tools.sculta.tempfile.mkdtemp", no_disk)

    result = Installed().run("width=55", project)

    assert result.exit_code == 1
    assert "Could not prepare the run: disk full" in result.stderr
    assert not list(project.glob(".sculta-run-*"))


def _real_sculta():
    tool = load_tools(ROOT / "config" / "capabilities.yaml")["sculta"]
    if not tool.available():
        pytest.skip("Sculta is not installed (npm install -g sculta-3d)")
    return tool


def test_real_sculta_exports_the_override_and_a_preview(project):
    result = _real_sculta().run("width=55", project)

    assert result.exit_code == 0, result.stderr
    assert "size=[55.00,30.00,5.00]" in result.stdout     # the override, not the file's 40
    assert (project / "assets" / "models" / "plate.glb").read_bytes()[:4] == b"glTF"
    assert (project / "assets" / "previews" / "plate.png").read_bytes().startswith(b"\x89PNG")
    assert not list(project.glob(".sculta-run-*"))
    assert (project / "sculta" / "plate.sculta").read_text(encoding="utf-8") == PLATE


def test_real_sculta_stl_must_be_in_mm(project):
    tool = _real_sculta()
    result = tool.run("format=stl", project)                 # PLATE says units("mm")
    assert result.exit_code == 0, result.stderr
    assert "size=[40.00,30.00,5.00]" in result.stdout
    assert (project / "stl" / "plate.stl").is_file()

    (project / "sculta" / "plate.sculta").write_text(PLATE.replace('"mm"', '"in"'), encoding="utf-8")
    result = tool.run("format=stl", project)
    assert result.exit_code == 1
    assert NOT_MM in result.stderr
    assert not (project / "stl" / "plate.stl").exists()


def test_real_sculta_takes_file_names_cmd_would_misread(project):
    """Run through Node, not npm's .cmd shim: & and ^ reach Sculta unchanged."""
    (project / "sculta" / "a&b^c.sculta").write_text(PLATE, encoding="utf-8")
    result = _real_sculta().run("file=sculta/a&b^c.sculta", project)

    assert result.exit_code == 0, result.stderr
    assert (project / "assets" / "models" / "a&b^c.glb").read_bytes()[:4] == b"glTF"


def test_real_sculta_fails_a_script_error_with_its_message(project):
    (project / "sculta" / "plate.sculta").write_text("plate = box(1, 1, 1) | nonsense(2)\n",
                                                     encoding="utf-8")
    result = _real_sculta().run("", project)

    assert result.exit_code != 0
    assert "nonsense" in (result.stdout + result.stderr)


class Guided(Sculta):
    def __init__(self, text):
        self.text = text

    def guide(self):
        return self.text


def test_a_guide_goes_to_tasks_that_name_the_tool_as_a_word():
    from app.tools import tool_guides
    tools = {"sculta": Guided("SPEC"), "openscad": Sculta(), "blender": Guided(None)}
    names = ["sculta", "openscad", "blender"]

    assert tool_guides(tools, names, "Write sculta/shelf.sculta") == {"sculta": "SPEC"}
    assert tool_guides(tools, names, "Model it with Sculta, 400 mm wide") == {"sculta": "SPEC"}
    assert tool_guides(tools, names, "A sculptural vase") == {}
    assert tool_guides(tools, ["openscad"], "Write sculta/shelf.sculta") == {}   # not the type's tool
    assert tool_guides(tools, names, "Open it in blender") == {}                  # no guide
    assert tool_guides(tools, None, "sculta") == {}


def test_the_guide_is_found_in_npms_windows_and_unix_layouts(tmp_path, monkeypatch):
    from app.tools import sculta as module
    windows = tmp_path / "win"
    unix = tmp_path / "unix"
    (unix / "bin").mkdir(parents=True)
    for package in (windows / "node_modules" / "sculta-3d", unix / "lib" / "node_modules" / "sculta-3d"):
        (package / "bin").mkdir(parents=True)
        (package / "bin" / "sculta.mjs").write_text("", encoding="utf-8")
        (package / "SKILL.md").write_text("# Sculta\n", encoding="utf-8")

    for launcher in (windows / "sculta.cmd", unix / "bin" / "sculta"):
        launcher.write_text("", encoding="utf-8")
        monkeypatch.setattr(module.shutil, "which", lambda name, found=launcher: str(found))
        assert Sculta().guide() == "# Sculta"

    monkeypatch.setattr(module.shutil, "which", lambda name: None)
    assert Sculta().guide() is None


def test_real_sculta_has_its_guide():
    guide = _real_sculta().guide()
    assert guide and "sculta" in guide.lower()
