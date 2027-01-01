import json
from pathlib import Path
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.adapters.base import EXIT_NOT_FOUND
from app.settings import ROOT
from app.tools import load_tools
from app.tools.base import EXIT_BAD_INPUT, ParamError
from app.tools.comfyui import ComfyUI

PNG = b"\x89PNG\r\n\x1a\nfake image"

# The shape of agent-kit's z-image-turbo workflow, cut down.
WORKFLOW = {
    "1": {"class_type": "UNETLoader", "inputs": {"unet_name": "z_image_turbo.safetensors"}},
    "5": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["2", 0], "text": "PROMPT"}},
    "6": {"class_type": "ConditioningZeroOut", "inputs": {"conditioning": ["5", 0]}},
    "8": {"class_type": "KSampler", "inputs": {"positive": ["5", 0], "negative": ["6", 0], "seed": 0}},
    "10": {"class_type": "SaveImage", "inputs": {"images": ["9", 0], "filename_prefix": "x"}},
}


class FakeComfy:
    """A stand-in ComfyUI: /system_stats, /upload/image, /prompt, /history/<id>, /view."""

    def __init__(self):
        self.queued = []                # the graphs it was sent
        self.uploads = []
        self.upload_error = None
        self.polls = {}                 # prompt id -> history calls so far
        self.fail_with = None           # an HTTP status to refuse /prompt with
        self.ext = ".png"               # what the save node names its file (".mp4" for SaveVideo)
        self.models = {}                # folder -> the model files it has (none: 404, as an old ComfyUI)
        self.key = "images"             # where /history lists it (VideoHelperSuite uses "gifs")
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
                if self.path == "/system_stats":
                    return self._send(200, {"system": {}})
                if self.path.startswith("/models/") and fake.models:
                    return self._send(200, fake.models[self.path.rsplit("/", 1)[1]])
                if self.path.startswith("/history/"):
                    prompt_id = self.path.rsplit("/", 1)[1]
                    fake.polls[prompt_id] = fake.polls.get(prompt_id, 0) + 1
                    if fake.polls[prompt_id] < 2:           # still running the first time
                        return self._send(200, {})
                    image = {"filename": f"{prompt_id}{fake.ext}", "subfolder": "", "type": "output"}
                    return self._send(200, {prompt_id: {
                        "outputs": {"10": {fake.key: [image], "animated": [fake.ext != ".png"]}},
                        "status": {"status_str": "success", "completed": True}}})
                if self.path.startswith("/view?"):
                    return self._send(200, PNG, "image/png")
                self._send(404, {})

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if self.path == "/upload/image":
                    fake.uploads.append(body)
                    if fake.upload_error:
                        return self._send(fake.upload_error, {"error": "upload rejected"})
                    return self._send(200, {"name": "server-picture.png", "subfolder": "hub", "type": "input"})
                if fake.fail_with:
                    return self._send(fake.fail_with, {"error": "value_not_in_list", "node_errors": {"1": "no model"}})
                fake.queued.append(json.loads(body)["prompt"])
                self._send(200, {"prompt_id": f"p{len(fake.queued)}", "number": 1})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"


@pytest.fixture
def comfy():
    fake = FakeComfy()
    yield fake
    fake.server.shutdown()


@pytest.fixture
def workflows(tmp_path):
    folder = tmp_path / "shared-workflows"
    folder.mkdir()
    (folder / "turbo.json").write_text(json.dumps(WORKFLOW), encoding="utf-8")
    picture_graph = json.loads(json.dumps(WORKFLOW))
    picture_graph["8"]["inputs"]["denoise"] = 0.6
    picture_graph["9"] = {"class_type": "LoadImage", "inputs": {"image": "placeholder.png"}}
    picture_graph["11"] = {"class_type": "VAEEncode", "inputs": {"pixels": ["9", 0], "vae": ["4", 2]}}
    picture_graph["8"]["inputs"]["latent_image"] = ["11", 0]     # img2img: the sampler starts from the picture
    (folder / "from-picture.json").write_text(json.dumps(picture_graph), encoding="utf-8")
    return folder


@pytest.fixture
def tool(comfy, workflows):
    tool = ComfyUI()
    tool.configure({"url": comfy.url, "workflows": [str(workflows)], "workflow": "turbo"})
    tool.poll_s = 0.01
    return tool


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "project"
    folder.mkdir()
    return folder


def test_available_only_while_the_server_answers(tool, comfy):
    assert tool.available()
    comfy.server.shutdown()
    comfy.server.server_close()
    assert not tool.available()


def test_an_image_is_queued_with_the_prompt_and_seed_and_saved_with_a_sidecar(tool, comfy, project):
    result = tool.run("prompt=Mossy stone wall, tileable\nseed=42", project)

    assert result.exit_code == 0, result.stderr
    [graph] = comfy.queued
    assert graph["5"]["inputs"]["text"] == "Mossy stone wall, tileable"
    assert graph["8"]["inputs"]["seed"] == 42
    image = project / "assets" / "generated" / "mossy_stone_wall_tileable_42.png"
    assert image.read_bytes() == PNG
    sidecar = json.loads(image.with_suffix(".json").read_text(encoding="utf-8"))
    assert sidecar["workflow"] == "turbo"
    assert sidecar["prompt"] == "Mossy stone wall, tileable"
    assert sidecar["seed"] == 42
    assert sidecar["model"] == ["z_image_turbo.safetensors"]
    assert sidecar["graph"]["8"]["inputs"]["seed"] == 42
    assert "Saved assets/generated/mossy_stone_wall_tileable_42.png" in result.stdout
    assert "seed=42" in result.command


def test_count_makes_one_image_per_seed(tool, comfy, project):
    result = tool.run("prompt=crate\nseed=7\ncount=3\nout=assets/textures", project)

    assert result.exit_code == 0, result.stderr
    assert [g["8"]["inputs"]["seed"] for g in comfy.queued] == [7, 8, 9]
    assert sorted(p.name for p in (project / "assets" / "textures").glob("*.png")) == [
        "crate_7.png", "crate_8.png", "crate_9.png"]


@pytest.mark.parametrize("extension, count, strength", [
    ("png", 3, 0.35),
    ("jpg", 1, 0.05),
    ("jpeg", 1, 1),
    ("webp", 1, 0.7),
])
def test_start_picture_is_uploaded_once_and_reused(tool, comfy, project, extension, count, strength):
    picture = f"concepts/source.{extension}"
    (project / "concepts").mkdir()
    (project / picture).write_bytes(PNG)

    result = tool.run(
        f"prompt=crate\nworkflow=from-picture\nimage={picture}\nstrength={strength}\nseed=7\ncount={count}",
        project,
    )

    assert result.exit_code == 0, result.stderr
    [upload] = comfy.uploads
    assert f'name="image"; filename="source.{extension}"'.encode() in upload
    assert PNG in upload
    assert len(comfy.queued) == count
    for seed, graph in enumerate(comfy.queued, start=7):
        assert graph["9"]["inputs"]["image"] == "hub/server-picture.png"
        assert graph["8"]["inputs"]["denoise"] == strength
        sidecar = json.loads((project / f"assets/generated/crate_{seed}.json").read_text(encoding="utf-8"))
        assert sidecar["image"] == picture
        assert sidecar["strength"] == strength


@pytest.mark.parametrize("params, problem", [
    ("workflow=from-picture", "starts from a picture: give image="),
    ("image=source.png", "makes pictures from text only"),
    ("strength=0.5", "strength= only goes with image="),
    ("workflow=from-picture\nimage=source.png\nstrength=0.049", "strength must be 0.05 to 1"),
    ("workflow=from-picture\nimage=source.png\nstrength=1.01", "strength must be 0.05 to 1"),
    ("workflow=from-picture\nimage=../outside.png", "file inside the project"),
    ("workflow=from-picture\nimage=missing.png", "does not exist"),
    ("workflow=from-picture\nimage=source.gif", "must be a .png, .jpg, .jpeg, .webp file"),
    ("workflow=from-picture\nimage=step:2", "that step has no picked picture yet"),
])
def test_invalid_start_picture_input_is_refused_before_upload(tool, comfy, project, params, problem):
    (project / "source.png").write_bytes(PNG)
    (project / "source.gif").write_bytes(PNG)
    (project.parent / "outside.png").write_bytes(PNG)

    result = tool.run(f"prompt=crate\n{params}", project)

    assert result.exit_code == EXIT_BAD_INPUT
    assert problem in result.stderr
    assert comfy.uploads == []
    assert comfy.queued == []


def test_a_failed_start_picture_upload_stops_the_run_before_queueing(tool, comfy, project):
    (project / "source.png").write_bytes(PNG)
    comfy.upload_error = 400

    result = tool.run("prompt=crate\nworkflow=from-picture\nimage=source.png\ncount=3", project)

    assert result.exit_code == 1
    assert "upload rejected" in result.stderr
    assert len(comfy.uploads) == 1
    assert comfy.queued == []


@pytest.mark.parametrize("workflow", ["z-image-turbo-img2img", "wan22-i2v"])
def test_shipped_start_picture_workflows_load_and_queue(tool, comfy, project, workflow):
    tool.configure({"url": comfy.url, "workflows": [str(ROOT / "config" / "workflows")]})
    (project / "source.png").write_bytes(PNG)

    result = tool.run(f"prompt=Racer walking\nworkflow={workflow}\nimage=source.png\nseed=42", project)

    assert result.exit_code == 0, result.stderr
    [graph] = comfy.queued
    [load_image] = [node for node in graph.values() if node["class_type"] == "LoadImage"]
    assert load_image["inputs"]["image"] == "hub/server-picture.png"
    [sampler] = [node for node in graph.values() if node["class_type"] == "KSampler"]
    assert sampler["inputs"]["seed"] == 42
    [text_id, _] = sampler["inputs"]["positive"]
    assert graph[text_id]["class_type"] == "CLIPTextEncode"
    assert graph[text_id]["inputs"]["text"] == "Racer walking"


def test_without_a_seed_one_is_picked_and_recorded(tool, comfy, project):
    result = tool.run("prompt=crate", project)
    seed = comfy.queued[0]["8"]["inputs"]["seed"]
    assert (project / "assets" / "generated" / f"crate_{seed}.json").is_file()
    assert result.exit_code == 0


def test_a_project_workflow_wins_over_the_shared_one(tool, comfy, project):
    own = json.loads(json.dumps(WORKFLOW))
    own["1"]["inputs"]["unet_name"] = "project_model.safetensors"
    (project / "workflows").mkdir()
    (project / "workflows" / "turbo.json").write_text(json.dumps(own), encoding="utf-8")

    tool.run("prompt=crate\nseed=1", project)

    assert comfy.queued[0]["1"]["inputs"]["unet_name"] == "project_model.safetensors"


@pytest.mark.parametrize("text, problem", [
    ("seed=1", "prompt= is required"),
    ("prompt=x\nsteps=20", "Unknown parameter steps"),
    ("prompt=x\nworkflow=missing", "No workflow named missing"),
    ("prompt=x\ncount=40", "count must be 1 to 16"),
    ("prompt=x\nseed=abc", "seed=abc is not a whole number"),
    ("prompt=x\nout=../elsewhere", "must be a folder inside the project"),
])
def test_bad_input_is_refused_before_anything_is_queued(tool, comfy, project, text, problem):
    with pytest.raises(ParamError, match=problem):
        tool.command_line(text, project)
    result = tool.run(text, project)
    assert result.exit_code == EXIT_BAD_INPUT
    assert comfy.queued == []


def test_a_ui_format_workflow_says_how_to_export_it(tool, workflows, project):
    (workflows / "ui.json").write_text(json.dumps({"nodes": [], "links": []}), encoding="utf-8")
    with pytest.raises(ParamError, match="Export \\(API\\)"):
        tool.command_line("prompt=x\nworkflow=ui", project)


def test_a_workflow_without_a_prompt_target_is_refused(tool, workflows, project):
    graph = {"1": {"class_type": "LoadImage", "inputs": {"image": "a.png"}}}
    (workflows / "plain.json").write_text(json.dumps(graph), encoding="utf-8")
    with pytest.raises(ParamError, match="can't set the prompt"):
        tool.command_line("prompt=x\nworkflow=plain", project)


def test_a_refused_workflow_reports_comfyuis_reason(tool, comfy, project):
    comfy.fail_with = 400
    result = tool.run("prompt=crate\nseed=1", project)
    assert result.exit_code == 1
    assert "ComfyUI answered 400" in result.stderr and "no model" in result.stderr


def test_comfyui_not_running_is_exit_127_with_a_hint(tool, comfy, project):
    comfy.server.shutdown()
    comfy.server.server_close()
    result = tool.run("prompt=crate\nseed=1", project)
    assert result.exit_code == EXIT_NOT_FOUND
    assert "not reachable" in result.stderr and "ak-comfy" in result.stderr


def test_file_names_keep_whole_words():
    from app.tools.comfyui import _slug
    assert _slug("mossy cobblestone ground texture, top-down, seamless") == "mossy_cobblestone_ground_texture_top"
    assert _slug("!!!") == "image"


def test_the_real_config_finds_the_default_workflow(project):
    tool = load_tools(ROOT / "config" / "capabilities.yaml")["comfyui"]
    if not any((folder / f"{tool.default_workflow}.json").is_file() for folder in tool.workflow_dirs):
        pytest.skip("agent-kit's workflows are not on this machine")
    assert "workflow=z-image-turbo" in tool.command_line("prompt=crate\nseed=5", project)


def test_a_video_is_saved_with_its_own_extension(tool, comfy, project):
    comfy.ext = ".mp4"                                    # SaveVideo's file
    result = tool.run("prompt=A fox in snow\nseed=7\nname=fox", project)
    assert result.exit_code == 0, result.stderr
    video = project / "assets" / "generated" / "fox.mp4"
    assert video.read_bytes() == PNG and not (project / "assets" / "generated" / "fox.png").exists()
    assert json.loads((project / "assets" / "generated" / "fox.mp4.json").read_text())["images"] == [
        "assets/generated/fox.mp4"]


def test_an_image_and_a_video_with_one_name_keep_their_own_sidecars(tool, comfy, project):
    out = project / "assets" / "generated"
    assert tool.run("prompt=A fox\nseed=1\nname=fox", project).exit_code == 0
    comfy.ext = ".mp4"
    assert tool.run("prompt=A fox running\nseed=2\nname=fox", project).exit_code == 0
    assert json.loads((out / "fox.json").read_text())["images"] == ["assets/generated/fox.png"]
    assert json.loads((out / "fox.mp4.json").read_text())["images"] == ["assets/generated/fox.mp4"]


def test_an_odd_extension_is_saved_as_png(tool, comfy, project):
    comfy.ext = ".exe"
    assert tool.run("prompt=x\nseed=1\nname=odd", project).exit_code == 0
    assert (project / "assets" / "generated" / "odd.png").is_file()


@pytest.mark.parametrize("key", ["gifs", "videos"])
def test_other_history_keys_are_saved_too(tool, comfy, project, key):
    comfy.ext, comfy.key = ".webm", key
    assert tool.run(f"prompt=x\nseed=1\nname={key}", project).exit_code == 0
    assert (project / "assets" / "generated" / f"{key}.webm").read_bytes() == PNG


def test_strength_is_refused_for_a_video_that_starts_from_a_picture(tool, comfy, project):
    # IP4 review: a video's latent isn't the picture, so there is nothing to keep of it.
    tool.configure({"url": comfy.url, "workflows": [str(ROOT / "config" / "workflows")]})
    (project / "source.png").write_bytes(PNG)
    result = tool.run("prompt=Racer walking\nworkflow=wan22-i2v\nimage=source.png\nstrength=0.5", project)
    assert result.exit_code == EXIT_BAD_INPUT and "doesn't apply to the workflow wan22-i2v" in result.stderr
    assert comfy.uploads == []


def test_an_upload_reply_without_a_name_fails_the_run(tool, comfy, project, monkeypatch):
    (project / "source.png").write_bytes(PNG)
    for reply in (b'{"subfolder": "hub"}', b'{"name": ""}', b'{"name": null, "subfolder": "hub"}', b'[]', b'nope'):
        monkeypatch.setattr(tool, "_open", lambda request, reply=reply: reply)
        result = tool.run("prompt=crate\nworkflow=from-picture\nimage=source.png", project)
        assert result.exit_code == 1 and "didn't say where it put the uploaded picture" in result.stderr


def test_a_workflow_with_two_pictures_to_load_is_refused(tool, comfy, project, workflows):
    graph = json.loads((workflows / "from-picture.json").read_text(encoding="utf-8"))
    graph["12"] = {"class_type": "LoadImage", "inputs": {"image": "other.png"}}
    graph["8"]["inputs"]["latent_image"] = []
    (workflows / "two-pictures.json").write_text(json.dumps(graph), encoding="utf-8")
    (project / "source.png").write_bytes(PNG)
    result = tool.run("prompt=crate\nworkflow=two-pictures\nimage=source.png", project)
    assert result.exit_code == EXIT_BAD_INPUT and "has 2 LoadImage nodes" in result.stderr
    del graph["12"]
    (workflows / "two-pictures.json").write_text(json.dumps(graph), encoding="utf-8")
    result = tool.run("prompt=crate\nworkflow=two-pictures\nimage=source.png\nstrength=0.5", project)
    assert result.exit_code == EXIT_BAD_INPUT and "doesn't apply" in result.stderr


def test_a_step_that_must_match_a_look_starts_from_its_picture(tool, workflows, project):
    """AC2: only where a workflow can start from a picture, and never over one the step names."""
    from app.tools.base import ParamError, parse_params
    tool.workflow_dirs = [Path(__file__).resolve().parents[1] / "config" / "workflows", workflows]
    (workflows / "z-image-turbo.json").write_text(json.dumps(WORKFLOW), encoding="utf-8")
    text = "prompt=the hero jumps\nworkflow=z-image-turbo\ncount=2"
    params = dict(parse_params(tool.with_look(text, "assets/look/hero.png", project)))
    assert params == {"prompt": "the hero jumps", "workflow": "z-image-turbo-img2img", "count": "2",
                      "image": "assets/look/hero.png"}
    video = dict(parse_params(tool.with_look("prompt=x\nworkflow=wan22-i2v", "hero.png", project)))
    assert (video["workflow"], video["image"]) == ("wan22-i2v", "hero.png")
    same = "prompt=x\nimage=b.png\nworkflow=z-image-turbo"
    assert tool.with_look(same, "hero.png", project) == same
    for text in ("prompt=x\nworkflow=wan21-t2v", "prompt=x\nworkflow=nope"):
        with pytest.raises(ParamError):
            tool.with_look(text, "hero.png", project)
