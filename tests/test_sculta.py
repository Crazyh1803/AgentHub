import pytest

from app.settings import ROOT
from app.tools import load_tools
from app.tools.base import EXIT_BAD_INPUT, ParamError
from app.tools.sculta import Sculta, script_value, with_overrides

PLATE = 'units("mm")\nwidth = 40  # across X\nplate = box(width, 30, 5, z0=0)\n'


@pytest.fixture
def project(tmp_path):
    (tmp_path / "sculta").mkdir()
    (tmp_path / "sculta" / "plate.sculta").write_text(PLATE, encoding="utf-8")
    return tmp_path


def test_each_script_exports_a_glb_and_a_preview_for_games(project):
    (project / "sculta" / "lid.sculta").write_text("lid = box(1, 1, 1)\n", encoding="utf-8")

    commands = Sculta().commands({}, project)

    assert commands == [
        ["eval", "--strict", "--out", "assets/models/lid.glb",
         "--render", "assets/previews/lid.png", "sculta/lid.sculta"],
        ["eval", "--strict", "--out", "assets/models/plate.glb",
         "--render", "assets/previews/plate.png", "sculta/plate.sculta"],
    ]


def test_print_formats_go_to_stl_with_unit_and_scene(project):
    commands = Sculta().commands({"format": "3mf", "unit": "mm", "scene": "true"}, project)

    assert commands == [["eval", "--strict", "--out", "stl/plate.3mf", "--render", "stl/plate.png",
                         "--unit", "mm", "--scene", "sculta/plate.sculta"]]


def test_overrides_run_from_an_edited_copy(project):
    commands = Sculta().commands({"width": "55"}, project)
    assert commands[0][-1] == ".sculta-run/plate.sculta"


@pytest.mark.parametrize("params, problem", [
    ({"file": "sculta/missing.sculta"}, "does not exist"),
    ({"file": "../outside.sculta"}, "inside the project"),
    ({"format": "fbx"}, "format=fbx"),
    ({"unit": "furlong"}, "unit=furlong"),
    ({"scene": "maybe"}, "scene=maybe"),
    ({"width": "box(1,1,1)"}, "number or"),
    ({"_tmp": "3"}, "not a name"),
])
def test_bad_input_is_refused(project, params, problem):
    with pytest.raises(ParamError, match=problem):
        Sculta().commands(params, project)


def test_no_scripts_is_bad_input_and_runs_nothing(tmp_path):
    result = Sculta().run("width=40", tmp_path)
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


def test_only_a_plain_value_line_is_overridden():
    source = "width = 40\nplate = box(width, 30, 5) | move(width, 0, 0)\n"
    assert with_overrides(source, {"plate": "3"}) == "plate = 3\n" + source


def test_capabilities_can_point_at_the_program(tmp_path):
    caps = tmp_path / "capabilities.yaml"
    caps.write_text("sculta:\n  executable: C:/Tools/npm/sculta.cmd\n", encoding="utf-8")
    assert load_tools(caps)["sculta"].executable.replace("\\", "/") == "C:/Tools/npm/sculta.cmd"
    assert load_tools()["sculta"].executable == "sculta"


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
    assert not (project / ".sculta-run").exists()
    assert (project / "sculta" / "plate.sculta").read_text(encoding="utf-8") == PLATE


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
    (windows / "node_modules" / "sculta-3d").mkdir(parents=True)
    (windows / "node_modules" / "sculta-3d" / "SKILL.md").write_text("# Sculta\n", encoding="utf-8")
    unix = tmp_path / "unix"
    (unix / "bin").mkdir(parents=True)
    (unix / "lib" / "node_modules" / "sculta-3d").mkdir(parents=True)
    (unix / "lib" / "node_modules" / "sculta-3d" / "SKILL.md").write_text("# Sculta\n", encoding="utf-8")

    for launcher in (windows / "sculta.cmd", unix / "bin" / "sculta"):
        launcher.write_text("", encoding="utf-8")
        monkeypatch.setattr(module.shutil, "which", lambda name, found=launcher: str(found))
        assert Sculta().guide() == "# Sculta"

    monkeypatch.setattr(module.shutil, "which", lambda name: None)
    assert Sculta().guide() is None


def test_real_sculta_has_its_guide():
    guide = _real_sculta().guide()
    assert guide and "sculta" in guide.lower()
