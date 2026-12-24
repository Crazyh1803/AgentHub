"""ComfyUI: queue an API-format workflow on a local ComfyUI server, wait for
it, and save the images (or videos, G6) in the project with a sidecar .json
(v0.3 step 8).

ComfyUI is a server, not a program, so this tool talks HTTP (urllib, no new
dependency) instead of starting a process. The hub never starts ComfyUI:
when it isn't running the tool shows as unavailable.

Parameters (one name=value per line):
  prompt=   required; goes into the text encoder feeding the sampler's
            "positive" input (the same rule as agent-kit's ak-comfy)
            (for flux2-klein-edit: what to change in the image= picture)
  workflow= the workflow's name; the project's workflows/<name>.json first,
            then the folders in capabilities.yaml. Defaults from there too:
            one for text alone, one (`edit_workflow`) for a step with image=
  seed=     the sampler's seed; random if not given. With count, the
            images use seed, seed+1, ...
  count=    how many images, 1-16 (default 1)
  out=      the project folder for the images (default assets/generated)
  name=     the file name (v0.4), so a later step can name the image; with
            count, name_1, name_2, ... Default: the prompt's words and the seed
  image=    (IP4) a picture in the project to start from: uploaded to
            ComfyUI and put into the workflow's LoadImage node. Needs a
            workflow that has one (flux2-klein-edit, z-image-turbo-img2img,
            wan22-i2v). A plan
            step may write image=step:N, the picture Dan picked at step N's
            check; the hub swaps in the file before the step runs.
  strength= (IP4) with image=, how far the result may move from the
            picture, 0.05-1 (the sampler's denoise; default: the workflow's)

Everything else in the workflow runs as saved. Each output is written as
<out>/<prompt words>_<seed>.<ext> (or <name>.<ext>) with a sidecar .json:
workflow, prompt, seed, model and the full graph that was queued. <ext> is
the one ComfyUI gave the file: .png for SaveImage, .mp4 or .webm for
SaveVideo/SaveWEBM, .webp for SaveAnimatedWEBP. The sidecar of a .png is
<stem>.json; any other is <stem><ext>.json, so an image and a video with
one name keep their own.
"""

import copy
import io
import json
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image

from app.settings import ROOT
from app import stopping
from app.adapters.base import EXIT_NOT_FOUND, EXIT_TIMED_OUT, RunResult, make_result
from app.tools.base import EXIT_BAD_INPUT, ParamError, Tool, number_param, parse_params

MODEL_FOLDERS = {"unet_name": "diffusion_models", "clip_name": "text_encoders", "vae_name": "vae"}
PARAMS = ("prompt", "workflow", "seed", "count", "out", "name", "image", "strength")
IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".webp")
LOAD_IMAGE = "LoadImage"
MAX_COUNT = 16
MODEL_INPUTS = ("ckpt_name", "unet_name")
OUTPUT_KEYS = ("images", "gifs", "videos")     # where save nodes list their files in /history
CANCEL_WAIT_S = 10      # after a stop: how long to see that ComfyUI let go of the job
REFERENCE = "ReferenceLatent"    # PM1: an edit workflow: the prompt says what to change in the picture
SEED_INPUTS = ("seed", "noise_seed")
BACKING = (255, 0, 255)         # behind a cut-out picture: ComfyUI drops the transparency, showing what lay under it
ON_BACKING = "Plain flat bright magenta background."
EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".mp4", ".webm", ".mov")


class ComfyUI(Tool):
    name = "comfyui"
    looked_at = True                # IP3: its steps stop for Dan's check when later steps use them
    executable = "ComfyUI"          # shown in the log; nothing is started
    heavy_job = "comfy"             # one heavy local job at a time (app/heavy_lock.py)
    check_timeout_s = 3

    def __init__(self):
        self.url = "http://127.0.0.1:8188"
        self.workflow_dirs: list[Path] = []
        self.default_workflow = ""
        self.edit_workflow = ""         # PM1: for a step that starts from a picture and names no workflow
        self._edit_ready = True
        self.out_dir = "assets/generated"
        self.poll_s = 1.0

    def configure(self, entry: dict) -> None:
        if isinstance(entry.get("url"), str) and entry["url"].strip():
            self.url = entry["url"].strip().rstrip("/")
        folders = entry.get("workflows") or []
        self.workflow_dirs = [_folder(str(f)) for f in folders if str(f).strip()]
        self.default_workflow = str(entry.get("workflow") or "")
        self.edit_workflow = str(entry.get("edit_workflow") or "")
        self.out_dir = str(entry.get("out") or self.out_dir)

    def available(self) -> bool:
        """True if the ComfyUI server answers."""
        try:
            with urllib.request.urlopen(f"{self.url}/system_stats", timeout=self.check_timeout_s) as response:
                up = response.status == 200
        except (OSError, ValueError):
            return False
        self._edit_ready = not up or self._has_edit_model()
        return up

    def _has_edit_model(self) -> bool:
        """PM1: False if ComfyUI says a model of the edit workflow isn't
        installed: a step with a picture then gets the usual workflow."""
        try:
            graph = _load_graph(self._workflow_file(self.edit_workflow, ROOT))
            for name, kind in MODEL_FOLDERS.items():
                needs = {node["inputs"][name] for node in graph.values() if name in node.get("inputs", {})}
                have = json.loads(self._open(f"{self.url}/models/{kind}", self.check_timeout_s)) if needs else []
                if needs and isinstance(have, list) and not needs <= set(have):
                    return False
        except (ParamError, _Failed, ValueError):
            pass                    # can't tell: ComfyUI explains it when it draws
        return True

    def command_line(self, text: str, workdir: Path) -> str:
        job = self._job(parse_params(text), workdir)
        return "\n".join(_describe(self.url, job, seed) for seed in job["seeds"])

    def run(self, text: str, workdir: Path) -> RunResult:
        started = datetime.now(timezone.utc)
        try:
            job = self._job(parse_params(text), workdir)
        except ParamError as exc:
            result = make_result(self.name, started, EXIT_BAD_INPUT, "", str(exc))
            result.command = "ComfyUI (not queued: bad input)"
            return result
        out = workdir / job["out"]
        out.mkdir(parents=True, exist_ok=True)
        lines, exit_code, error = [], 0, ""
        if job["image"]:            # IP4: once, before the images that start from it
            try:
                job["uploaded"] = self._upload(workdir / job["image"], job["backing"])
            except _Failed as exc:
                result = make_result(self.name, started, exc.exit_code, "", str(exc))
                result.command = "\n".join(_describe(self.url, job, seed) for seed in job["seeds"])
                return result
        for seed in job["seeds"]:
            if stopping.asked():
                exit_code, error = stopping.EXIT_STOPPED, "Stopped: the images above were made before that."
                break
            try:
                saved = self._generate(job, seed, out, workdir)
            except _Failed as exc:
                exit_code, error = exc.exit_code, str(exc)
                break
            lines += [f"Saved {path}" for path in saved]
        result = make_result(self.name, started, exit_code, "\n".join(lines), error)
        result.command = "\n".join(_describe(self.url, job, seed) for seed in job["seeds"])
        return result

    # -- the job ---------------------------------------------------------

    def _job(self, params: dict[str, str], workdir: Path) -> dict:
        """Check the parameters and load the workflow. Raises ParamError."""
        unknown = [name for name in params if name not in PARAMS]
        if unknown:
            raise ParamError(f"Unknown parameter {', '.join(unknown)}: use {', '.join(PARAMS)}")
        prompt = params.get("prompt", "").strip()
        if not prompt:
            raise ParamError("prompt= is required: what the image should show")
        name = self._workflow_name(params, bool(params.get("image", "").strip()), workdir)
        if not name:
            raise ParamError("No workflow: set workflow= or `workflow` in config/capabilities.yaml")
        graph = _load_graph(self._workflow_file(name, workdir))
        sampler, text_node = _prompt_targets(graph)
        count = _int(params.get("count", "1"), "count")
        if not 1 <= count <= MAX_COUNT:
            raise ParamError(f"count must be 1 to {MAX_COUNT}")
        seed = _int(params["seed"], "seed") if params.get("seed") else random.randrange(2**32)
        out = params.get("out", "").strip() or self.out_dir
        if not (workdir / out).resolve().is_relative_to(workdir.resolve()):
            raise ParamError(f"out={out} must be a folder inside the project")
        stem = params.get("name", "").strip()
        if stem and not re.fullmatch(r"[A-Za-z0-9_-]{1,60}", stem):
            raise ParamError(f"name={stem}: use letters, digits, _ and - only")
        seeds = [seed + i for i in range(count)]
        stems = {s: (f"{stem}_{i + 1}" if count > 1 else stem) if stem else f"{_slug(prompt)}_{s}"
                 for i, s in enumerate(seeds)}
        image, load, strength = _start_picture(dict(params), graph, name, sampler, workdir)
        backing = bool(image) and _edits(graph) and _see_through(workdir / image)
        return {"name": name, "graph": graph, "backing": backing, "sampler": sampler, "text_node": text_node,
                "prompt": prompt, "seeds": seeds, "stems": stems, "out": Path(out).as_posix(),
                "image": image, "load": load, "strength": strength, "uploaded": None}

    def with_look(self, text: str, picture: str, workdir: Path) -> str:
        """AC2: a step's parameters, starting from the approved look `picture`
        when they name no image (one made from it, say): with the
        `<workflow>-img2img` beside a text-only workflow, or one that already
        starts from a picture. Raises ParamError when there is no way to:
        from text alone it would draw something new."""
        params = dict(parse_params(text))
        if params.get("image", "").strip():
            return text
        name = self._workflow_name(params, True, workdir)
        graph = _load_graph(self._workflow_file(name, workdir))
        if not any(node.get("class_type") == LOAD_IMAGE for node in graph.values()):
            try:
                self._workflow_file(f"{name}-img2img", workdir)
            except ParamError:
                raise ParamError(f"the workflow {name} makes pictures from text only, so it can't match {picture}: "
                                 "use flux2-klein-edit, or wan22-i2v for a video") from None
            name = f"{name}-img2img"
        dropped = ("workflow", "image", *(("strength",) if _edits(graph) else ()))
        given = [line for line in text.splitlines() if line.split("=", 1)[0].strip() not in dropped]
        return "\n".join([f"workflow={name}", f"image={picture}", *given])

    def _workflow_name(self, params: dict, from_picture: bool, workdir: Path) -> str:
        """The workflow a job names, else the default for how it starts."""
        named = params.get("workflow", "").strip()
        if named or not from_picture or not self.edit_workflow:
            return named or self.default_workflow
        if self._edit_ready:
            return self.edit_workflow
        try:                        # its model isn't installed: the usual one that takes a picture
            self._workflow_file(f"{self.default_workflow}-img2img", workdir)
            return f"{self.default_workflow}-img2img"
        except ParamError:
            return self.default_workflow

    def _workflow_file(self, name: str, workdir: Path) -> Path:
        for folder in [workdir / "workflows", *self.workflow_dirs]:
            path = folder / f"{name}.json"
            if path.is_file():
                return path
        raise ParamError(f"No workflow named {name}: looked in the project's workflows/ and "
                         f"{', '.join(str(f) for f in self.workflow_dirs) or 'no other folders'}")

    # -- talking to ComfyUI ----------------------------------------------

    def _generate(self, job: dict, seed: int, out: Path, workdir: Path) -> list[str]:
        """Queue one image, wait, save it and its sidecar. Raises _Failed."""
        graph = copy.deepcopy(job["graph"])
        graph[job["text_node"]]["inputs"]["text"] = _on_backing(job)
        graph[job["sampler"]]["inputs"][_seed_input(graph[job["sampler"]])] = seed
        if job["uploaded"]:         # IP4: start from Dan's picture
            graph[job["load"]]["inputs"]["image"] = job["uploaded"]
            if job["strength"] is not None:
                graph[job["sampler"]]["inputs"]["denoise"] = job["strength"]
        queued = self._post("/prompt", {"prompt": graph, "client_id": str(uuid.uuid4())})
        prompt_id = queued.get("prompt_id")
        if not prompt_id:
            raise _Failed(f"ComfyUI did not queue the workflow: {json.dumps(queued)[:2000]}")
        entry = self._wait(prompt_id)
        images = [image for node in (entry.get("outputs") or {}).values() for key in OUTPUT_KEYS
                  for image in node.get(key, []) if isinstance(image, dict) and image.get("type", "output") == "output"]
        if not images:
            raise _Failed("ComfyUI finished but made no images or videos "
                          "(does the workflow have a SaveImage or SaveVideo node?)")
        saved = []
        stem = job["stems"][seed]
        for index, image in enumerate(images):
            ext = Path(str(image.get("filename", ""))).suffix.lower()
            ext = ext if ext in EXTENSIONS else ".png"
            name = f"{stem}{ext}" if len(images) == 1 else f"{stem}_{index + 1}{ext}"
            (out / name).write_bytes(self._get_bytes("/view?" + urllib.parse.urlencode(
                {k: image.get(k, "") for k in ("filename", "subfolder", "type")})))
            saved.append((out / name).relative_to(workdir).as_posix())
        sidecar = {
            "workflow": job["name"], "prompt": job["prompt"], "seed": seed,
            **({"image": job["image"], "strength": job["strength"]} if job["image"] else {}),
            "model": _models(graph), "comfyui": self.url, "prompt_id": prompt_id,
            "images": saved, "graph": graph,
        }
        (out / sidecar_name(stem, saved)).write_text(json.dumps(sidecar, indent=2), encoding="utf-8")
        return saved

    def _upload(self, image: Path, backing: bool = False) -> str:
        """Send the image to ComfyUI's input folder; its name there. With
        `backing`, a cut-out picture goes on plain magenta."""
        data = _with_backing(image) if backing else image.read_bytes()
        boundary = uuid.uuid4().hex
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{image.name}\"\r\n"
                "Content-Type: application/octet-stream\r\n\r\n").encode() + data + (
                f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"subfolder\"\r\n\r\nhub"
                f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"overwrite\"\r\n\r\ntrue"
                f"\r\n--{boundary}--\r\n").encode()
        request = urllib.request.Request(f"{self.url}/upload/image", data=body,
                                         headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            answer = json.loads(self._open(request))
            name, subfolder = answer["name"], answer.get("subfolder") or ""
        except (ValueError, KeyError, TypeError, AttributeError):
            name, subfolder = None, ""
        if not isinstance(name, str) or not name.strip() or not isinstance(subfolder, str):
            raise _Failed("ComfyUI didn't say where it put the uploaded picture")
        return f"{subfolder}/{name}" if subfolder else name

    def _wait(self, prompt_id: str) -> dict:
        deadline = time.monotonic() + self.run_timeout_s
        while True:
            if stopping.asked():
                raise _Failed(self._cancel(prompt_id), stopping.EXIT_STOPPED)
            if time.monotonic() >= deadline:
                break
            try:
                entry = self._get_json(f"/history/{prompt_id}").get(prompt_id)
            except _Failed:
                if stopping.asked():
                    continue            # still cancel it, or say that it can't be
                raise
            if entry:
                status = entry.get("status") or {}
                if status.get("status_str") == "error":
                    raise _Failed(f"ComfyUI reported an error: {json.dumps(status.get('messages'))[:2000]}")
                if status.get("completed", True):
                    return entry
            time.sleep(self.poll_s)
        raise _Failed(f"Timed out after {self.run_timeout_s / 60:g} minutes waiting for ComfyUI "
                      f"(prompt {prompt_id} may still be running there)", EXIT_TIMED_OUT)

    def _cancel(self, prompt_id: str) -> str:
        """Take the job off ComfyUI's queue, or interrupt it if it is the one
        running: never someone else's. What to say about it."""
        left = f"Stopped, but ComfyUI may still be working on prompt {prompt_id}"
        try:
            self._open(self._request("/queue", {"delete": [prompt_id]}))
            if self._is_running(prompt_id):
                if not self._interrupts_one():
                    return f"{left}: this version can only interrupt whatever is running, so the hub left it."
                self._open(self._request("/interrupt", {"prompt_id": prompt_id}))
                deadline = time.monotonic() + CANCEL_WAIT_S
                while self._is_running(prompt_id):
                    if time.monotonic() >= deadline:
                        return f"{left}: it was told to stop and will after its current step."
                    time.sleep(self.poll_s)
        except (_Failed, ValueError, TypeError, AttributeError) as exc:
            return f"{left}: {exc}"
        return "Stopped: the hub cancelled the job in ComfyUI."

    def _is_running(self, prompt_id: str) -> bool:
        return any(prompt_id in job for job in self._get_json("/queue").get("queue_running") or [])

    def _interrupts_one(self) -> bool:
        """/interrupt takes a prompt_id since ComfyUI 0.3.57; before that it
        ends whichever job runs, maybe another program's."""
        version = str((self._get_json("/system_stats").get("system") or {}).get("comfyui_version") or "")
        numbers = re.findall(r"\d+", version)[:3]
        return len(numbers) == 3 and tuple(map(int, numbers)) >= (0, 3, 57)

    def _post(self, path: str, body: dict) -> dict:
        return json.loads(self._open(self._request(path, body)))

    def _request(self, path: str, body: dict) -> urllib.request.Request:
        data = json.dumps(body).encode("utf-8")
        return urllib.request.Request(f"{self.url}{path}", data=data, headers={"Content-Type": "application/json"})

    def _get_json(self, path: str) -> dict:
        return json.loads(self._open(f"{self.url}{path}") or b"{}")

    def _get_bytes(self, path: str) -> bytes:
        return self._open(f"{self.url}{path}")

    def _open(self, request, timeout_s: float = 60) -> bytes:
        try:
            with urllib.request.urlopen(request, timeout=timeout_s) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            # ComfyUI explains a refused workflow (missing model, bad node) in the body.
            raise _Failed(f"ComfyUI answered {exc.code}: {exc.read().decode('utf-8', 'replace')[:2000]}")
        except (OSError, ValueError) as exc:
            raise _Failed(f"ComfyUI is not reachable at {self.url}: {exc}. "
                          "Start it (ak-comfy does), then press Recheck.", EXIT_NOT_FOUND)


class _Failed(Exception):
    def __init__(self, message: str, exit_code: int = 1):
        super().__init__(message)
        self.exit_code = exit_code


def _folder(value: str) -> Path:
    """A workflow folder from capabilities.yaml: ~ expanded, a relative one
    from the hub's folder (config/workflows, the hub's own, G6)."""
    path = Path(value).expanduser()
    return path if path.is_absolute() else ROOT / path


def _load_graph(path: Path) -> dict:
    try:
        graph = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ParamError(f"Could not read the workflow {path.name}: {exc}") from exc
    if isinstance(graph, dict) and "nodes" in graph and "links" in graph:
        raise ParamError(f"{path.name} is a UI-format workflow: in ComfyUI use "
                         "Workflow > Export (API) and save that instead")
    if not isinstance(graph, dict) or not all(isinstance(n, dict) and "class_type" in n for n in graph.values()):
        raise ParamError(f"{path.name} is not an API-format ComfyUI workflow")
    return graph


def _prompt_targets(graph: dict) -> tuple[str, str]:
    """(node with the seed, text node): the first node with a positive input
    that a text encoder feeds, straight or through ReferenceLatent (PM1), and
    the node with the seed, which may be one of its own (RandomNoise)."""
    noise = next((node_id for node_id, node in graph.items() if "noise_seed" in node.get("inputs", {})
                  and "positive" not in node["inputs"]), None)
    for node_id, node in graph.items():
        inputs = node.get("inputs", {})
        seeded = node_id if any(name in inputs for name in SEED_INPUTS) else noise
        if seeded is None or not isinstance(inputs.get("positive"), list):
            continue
        text_node, passed = str(inputs["positive"][0]), set()
        while graph.get(text_node, {}).get("class_type") == REFERENCE and text_node not in passed:
            passed.add(text_node)       # a workflow that links in a circle ends here
            link = graph[text_node].get("inputs", {}).get("conditioning")
            text_node = str(link[0]) if isinstance(link, list) and link else ""
        if "text" in graph.get(text_node, {}).get("inputs", {}):
            return seeded, text_node
    raise ParamError("The workflow has no sampler with a seed whose positive input comes "
                     "from a text encoder, so the hub can't set the prompt")


def _seed_input(node: dict) -> str:
    return next((name for name in SEED_INPUTS if name in node["inputs"]), "seed")


def _edits(graph: dict) -> bool:
    """PM1: whether the workflow changes its picture as the prompt says."""
    return any(node.get("class_type") == REFERENCE for node in graph.values())


def _on_backing(job: dict) -> str:
    if job["backing"] and "background" not in job["prompt"].lower():
        return f"{job['prompt'].rstrip().rstrip('.')}. {ON_BACKING}"
    return job["prompt"]


def _see_through(image: Path) -> bool:
    try:
        with Image.open(image) as opened:
            return opened.convert("RGBA").getchannel("A").getextrema()[0] < 255
    except (OSError, ValueError):
        return False            # ComfyUI says what is wrong with it


def _with_backing(image: Path) -> bytes:
    with Image.open(image) as opened:
        picture = opened.convert("RGBA")
    flat = Image.new("RGBA", picture.size, (*BACKING, 255))
    flat.alpha_composite(picture)
    data = io.BytesIO()
    flat.convert("RGB").save(data, "PNG")
    return data.getvalue()


def _start_picture(params: dict[str, str], graph: dict, name: str, sampler: str,
                   workdir: Path) -> tuple[str | None, str | None, float | None]:
    """IP4: (the picture's path in the project, the LoadImage node, strength),
    or Nones for a workflow that makes pictures from text only. Raises ParamError."""
    loads = [node_id for node_id, node in graph.items() if node.get("class_type") == LOAD_IMAGE]
    image = params.get("image", "").strip()
    if not image:
        if loads:
            raise ParamError(f"The workflow {name} starts from a picture: give image= (a picture in the project)")
        if params.get("strength", "").strip():
            raise ParamError("strength= only goes with image=")
        return None, None, None
    if image.startswith("step:"):
        raise ParamError(f"image={image}: that step has no picked picture yet (check it first)")
    if len(loads) > 1:
        raise ParamError(f"The workflow {name} has {len(loads)} LoadImage nodes; the hub fills one")
    if not loads:
        raise ParamError(f"The workflow {name} makes pictures from text only: for image= use "
                         "flux2-klein-edit or z-image-turbo-img2img, or wan22-i2v for a video")
    path = (workdir / image).resolve()
    if path.suffix.lower() not in IMAGE_TYPES or not path.is_relative_to(workdir.resolve()):
        raise ParamError(f"image={image} must be a {', '.join(IMAGE_TYPES)} file inside the project")
    if not path.is_file():
        raise ParamError(f"image={image} does not exist")
    strength = None
    if params.get("strength", "").strip():
        inputs = graph[sampler].get("inputs", {})
        latent = inputs.get("latent_image")
        encoded = isinstance(latent, list) and bool(latent) and graph.get(str(latent[0]), {}).get("class_type") == "VAEEncode"
        if "denoise" not in inputs or not encoded:     # a video's latent isn't the picture: nothing to keep
            raise ParamError(f"strength= doesn't apply to the workflow {name}: leave it out")
        strength = number_param(params, "strength", 1.0, 0.05, 1.0, whole=False)
    return path.relative_to(workdir.resolve()).as_posix(), loads[0], strength


def _models(graph: dict) -> list[str]:
    return [str(node["inputs"][key]) for node in graph.values() for key in MODEL_INPUTS
            if key in node.get("inputs", {})]


def _int(value: str, name: str) -> int:
    try:
        return int(value)
    except ValueError:
        raise ParamError(f"{name}={value} is not a whole number") from None


def sidecar_name(stem: str, saved: list[str]) -> str:
    """<stem>.json beside a .png (what the sketchbook reads), <stem><ext>.json otherwise."""
    ext = Path(saved[0]).suffix if saved else ".png"
    return f"{stem}.json" if ext == ".png" else f"{stem}{ext}.json"


def _slug(text: str, limit: int = 40) -> str:
    """The prompt's first words for a file name, cut at a word boundary."""
    slug = ""
    for word in re.findall(r"[a-z0-9]+", text.lower()):
        candidate = f"{slug}_{word}" if slug else word
        if len(candidate) > limit:
            break
        slug = candidate
    return slug or re.sub(r"[^a-z0-9]", "", text.lower())[:limit] or "image"


def _describe(url: str, job: dict, seed: int) -> str:
    return f"POST {url}/prompt workflow={job['name']} seed={seed} -> {job['out']}/{job['stems'][seed]}.png"
