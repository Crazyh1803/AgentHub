"""v0.4 step 6 tools: model3d, mesh_finish, sprites, blender_make, blender_script."""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.mcp_server import tools_for
from app.settings import ROOT
from app.tools import load_tools
from app.tools.base import EXIT_BAD_INPUT, ParamError
from app.tools.blender_make import BlenderMake
from app.tools.blender_script import BlenderScript
from app.tools.comfyui import ComfyUI
from app.tools.mesh_finish import SCRIPT as FINISH_SCRIPT
from app.tools.mesh_finish import MeshFinish
from app.tools.model3d import Model3D, trellis_graph
from app.tools.sprites import SCRIPT as SPRITES_SCRIPT
from app.tools.sprites import Sprites

GLB = b"glTF fake model"


@pytest.fixture
def project(tmp_path):
    for folder in ("assets/models/raw", "assets/concepts", ".ai/blender"):
        (tmp_path / folder).mkdir(parents=True)
    (tmp_path / "assets/models/raw/barn.glb").write_bytes(GLB)
    (tmp_path / "assets/models/crate.glb").write_bytes(GLB)
    (tmp_path / "assets/models/house.blend").write_bytes(b"BLENDER")
    (tmp_path / "assets/concepts/barn.png").write_bytes(b"\x89PNG")
    (tmp_path / ".ai/blender/tree.py").write_text("print('tree')", encoding="utf-8")
    return tmp_path


# --- mesh_finish ------------------------------------------------------------------

def test_mesh_finish_reduces_every_raw_mesh_with_defaults(project):
    assert MeshFinish().commands({}, project) == [[
        "--background", "--factory-startup", "--python", FINISH_SCRIPT.as_posix(), "--",
        "assets/models/raw/barn.glb", "assets/models/barn.glb", "assets/previews/barn.png",
        "5000", "1024", "200"]]


@pytest.mark.parametrize("params, problem", [
    ({"tris": "50"}, "tris must be 100 to 200000"),
    ({"tex": "big"}, "tex=big is not a whole number"),
    ({"colour": "red"}, "Unknown parameter colour"),
    ({"file": "assets/models/crate.blend"}, "must be a .glb file"),
])
def test_mesh_finish_refuses_bad_input(project, params, problem):
    with pytest.raises(ParamError, match=problem):
        MeshFinish().commands(params, project)


# --- sprites -------------------------------------------------------------------------

def test_sprites_renders_each_glb_from_8_angles_by_default(project):
    assert Sprites().commands({}, project) == [[
        "--background", "--factory-startup", "--python", SPRITES_SCRIPT.as_posix(), "--",
        "assets/models/crate.glb", "assets/sprites/crate", "crate", "8", "128", "30"]]


def test_sprites_opens_a_blend_instead_of_importing(project):
    [command] = Sprites().commands({"file": "assets/models/house.blend", "dirs": "4", "size": "64",
                                    "elevation": "90", "out": "art/sprites"}, project)
    assert command[:3] == ["--background", "--factory-startup", "assets/models/house.blend"]
    assert command[-6:] == ["-", "art/sprites/house", "house", "4", "64", "90"]


def test_sprites_keeps_its_output_inside_the_project(project):
    with pytest.raises(ParamError, match="must be a folder inside the project"):
        Sprites().commands({"out": "../elsewhere"}, project)


# --- blender_make --------------------------------------------------------------------

def test_blender_make_names_and_sizes_by_generator(project):
    args = BlenderMake().command_args({"make": "terrain", "seed": "3"}, project)
    assert args[-6:] == ["terrain", "assets/models/terrain.glb", "assets/previews/terrain.png", "3", "20", "2"]
    args = BlenderMake().command_args({"make": "Rock", "name": "big_rock", "size": "2.5"}, project)
    assert args[-6:] == ["rock", "assets/models/big_rock.glb", "assets/previews/big_rock.png", "1", "2.5", "2"]


@pytest.mark.parametrize("params, problem", [
    ({}, "make= is required: one of crate, rock, tree, terrain"),
    ({"make": "dragon"}, "make= is required"),
    ({"make": "rock", "name": "../x"}, "use letters, digits"),
    ({"make": "rock", "size": "0"}, "size must be 0.1 to 100"),
])
def test_blender_make_refuses_bad_input(project, params, problem):
    with pytest.raises(ParamError, match=problem):
        BlenderMake().command_args(params, project)


# --- blender_script -------------------------------------------------------------------

def test_blender_script_passes_the_other_parameters_to_the_script(project):
    args = BlenderScript().command_args({"script": ".ai/blender/tree.py", "file": "assets/models/house.blend",
                                         "height": "8", "branches": "5"}, project)
    assert args == ["--background", "--factory-startup", "assets/models/house.blend", "--python",
                    ".ai/blender/tree.py", "--", "--height=8", "--branches=5"]


@pytest.mark.parametrize("params, problem", [
    ({}, "script= is required"),
    ({"script": "../evil.py"}, "must be a .py file inside the project"),
    ({"script": ".ai/blender/missing.py"}, "does not exist"),
])
def test_blender_script_only_runs_a_script_in_the_project(project, params, problem):
    with pytest.raises(ParamError, match=problem):
        BlenderScript().command_args(params, project)


def test_blender_script_is_never_offered_to_agents(tmp_path):
    caps = tmp_path / "capabilities.yaml"
    caps.write_text("blender_script:\n  can_drive: [hub, claude_code]\n"
                    "blender_make:\n  can_drive: [hub, claude_code]\n", encoding="utf-8")
    offered = tools_for("claude_code", caps)
    assert "blender_make" in offered
    assert "blender_script" not in offered


def test_the_shipped_config_sets_up_every_new_tool():
    tools = load_tools(ROOT / "config" / "capabilities.yaml")
    for name in ("model3d", "mesh_finish", "sprites", "blender_make", "blender_script"):
        assert name in tools
    assert tools["sprites"].executable == tools["blender"].executable
    assert tools["model3d"].out_dir == "assets/models/raw"


# --- model3d ----------------------------------------------------------------------------

class FakeComfy:
    """Upload, queue, history with a 3D output, view."""

    def __init__(self):
        self.queued, self.uploads = [], []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _send(self, status, body, kind="application/json"):
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path.startswith("/history/"):
                    prompt_id = self.path.rsplit("/", 1)[1]
                    item = {"filename": "barn_00001_.glb", "subfolder": "hub", "type": "output"}
                    return self._send(200, {prompt_id: {"outputs": {"300": {"3d": [item]}},
                                                        "status": {"status_str": "success", "completed": True}}})
                if self.path.startswith("/view?"):
                    return self._send(200, GLB, "model/gltf-binary")
                self._send(200, {})

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if self.path == "/upload/image":
                    fake.uploads.append(body)
                    return self._send(200, {"name": "barn.png", "subfolder": "hub", "type": "input"})
                fake.queued.append(json.loads(body)["prompt"])
                self._send(200, {"prompt_id": "p1"})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def comfy():
    fake = FakeComfy()
    yield fake
    fake.server.shutdown()


def tool_for(comfy):
    tool = Model3D()
    tool.configure({"url": comfy.url})
    tool.poll_s = 0
    return tool


def test_model3d_uploads_queues_trellis_and_saves_the_glb(project, comfy, monkeypatch):
    shared_upload = ComfyUI._upload
    upload_paths = []

    def record_upload(tool, image):
        upload_paths.append(image)
        return shared_upload(tool, image)

    monkeypatch.setattr(ComfyUI, "_upload", record_upload)
    result = tool_for(comfy).run("image=assets/concepts/barn.png\nseed=7\nres=512", project)
    assert result.exit_code == 0, result.stderr
    assert upload_paths == [project.resolve() / "assets/concepts/barn.png"]
    assert result.stdout == "Saved assets/models/raw/barn.glb"
    assert (project / "assets/models/raw/barn.glb").read_bytes() == GLB
    [graph] = comfy.queued
    assert graph["122"]["inputs"]["image"] == "hub/barn.png"
    assert graph["94"]["inputs"]["target_resolution"] == 512
    assert graph["3"]["inputs"]["seed"] == 7
    [upload] = comfy.uploads
    assert b'filename="barn.png"' in upload
    sidecar = json.loads((project / "assets/models/raw/barn.json").read_text(encoding="utf-8"))
    assert (sidecar["image"], sidecar["seed"], sidecar["res"]) == ("assets/concepts/barn.png", 7, 512)
    assert "trellis_2_int8_convrot.safetensors" in sidecar["model"]
    assert "res=512 seed=7 -> assets/models/raw/barn.glb" in result.command


@pytest.mark.parametrize("params, problem", [
    ("res=1024", "image= is required"),
    ("image=assets/models/crate.glb", "must be a .png, .jpg, .jpeg, .webp file"),
    ("image=assets/concepts/none.png", "does not exist"),
    ("image=assets/concepts/barn.png\nres=800", "res must be one of 512, 1024, 1536"),
    ("image=assets/concepts/barn.png\nprompt=barn", "Unknown parameter prompt"),
])
def test_model3d_refuses_bad_input_before_queueing(project, comfy, params, problem):
    result = tool_for(comfy).run(params, project)
    assert result.exit_code == EXIT_BAD_INPUT
    assert problem in result.stderr
    assert comfy.queued == []


def test_the_trellis_graph_ends_in_vertex_colours_saved_as_glb():
    graph = trellis_graph("x.png", 1024, 5, "hub/x")
    assert graph["300"] == {"class_type": "SaveGLB", "inputs": {"mesh": ["252", 0], "filename_prefix": "hub/x"}}
    assert graph["252"]["class_type"] == "PaintMesh"
    assert graph["12"]["inputs"]["seed"] == 6          # the texture stage's own seed
