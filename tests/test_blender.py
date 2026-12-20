import hashlib
import re
import subprocess

import pytest

from app.settings import ROOT
from app.tools import load_tools
from app.tools.base import EXIT_BAD_INPUT, ParamError
from app.tools.blender import SCRIPT, Blender


@pytest.fixture
def project(tmp_path):
    (tmp_path / "assets" / "models").mkdir(parents=True)
    (tmp_path / "assets" / "models" / "crate.blend").write_bytes(b"BLENDER")
    return tmp_path


def test_each_blend_gets_info_preview_and_glb_by_default(project):
    assert Blender().commands({}, project) == [[
        "--background", "--factory-startup", "assets/models/crate.blend",
        "--python", SCRIPT.as_posix(), "--", "info,preview,glb",
        "assets/models/crate.glb", "assets/previews/crate.png",
    ]]


def test_do_picks_the_actions(project):
    [command] = Blender().commands({"do": "glb, info, glb"}, project)
    assert command[6] == "glb,info"


@pytest.mark.parametrize("params, problem", [
    ({"do": "render"}, "use one or more of info, preview, glb"),
    ({"scale": "2"}, "Unknown parameter scale"),
    ({"file": "assets/models/missing.blend"}, "does not exist"),
    ({"file": "assets/models/crate.obj"}, "must be a .blend file"),
])
def test_bad_input_is_refused(project, params, problem):
    with pytest.raises(ParamError, match=problem):
        Blender().commands(params, project)


def test_no_blend_files_is_bad_input(tmp_path):
    result = Blender().run("", tmp_path)
    assert result.exit_code == EXIT_BAD_INPUT
    assert "no .blend files in assets/models/" in result.stderr


def test_the_hub_script_is_not_loaded_as_a_tool():
    assert SCRIPT.is_file()
    assert "blender_hub" not in load_tools()


MAKE_MONKEY = (
    "import bpy, sys; bpy.ops.wm.read_factory_settings(use_empty=True); "
    "bpy.ops.mesh.primitive_monkey_add(); m = bpy.context.object.modifiers.new('s', 'SUBSURF'); "
    "m.levels = 1; bpy.ops.wm.save_as_mainfile(filepath=sys.argv[-1])"
)


@pytest.mark.slow
def test_real_blender_reports_previews_and_exports(project):
    """Uses Blender as set in config/capabilities.yaml; skipped without it."""
    tool = load_tools(ROOT / "config" / "capabilities.yaml")["blender"]
    if not tool.available():
        pytest.skip("Blender is not installed")
    blend = project / "assets" / "models" / "monkey.blend"
    subprocess.run([tool.executable, "--background", "--factory-startup", "--python-expr", MAKE_MONKEY,
                    "--", str(blend)], check=True, capture_output=True, timeout=300)
    (project / "assets" / "models" / "crate.blend").unlink()
    before = hashlib.sha256(blend.read_bytes()).hexdigest()

    result = tool.run("", project)

    assert result.exit_code == 0, result.stderr[-2000:]
    triangles = int(re.search(r"^HUB triangles: (\d+)$", result.stdout, re.M).group(1))
    assert triangles > 968                  # the plain monkey has 968: the modifier counts
    assert result.stdout.startswith("HUB ")     # the hub's lines come before Blender's chatter
    assert (project / "assets" / "models" / "monkey.glb").read_bytes()[:4] == b"glTF"
    assert (project / "assets" / "previews" / "monkey.png").read_bytes()[:4] == b"\x89PNG"
    assert hashlib.sha256(blend.read_bytes()).hexdigest() == before     # never saved
