"""Model3D: a 3D model from one image, with TRELLIS.2 on the local ComfyUI
server (v0.4 step 6). Shape and colours, no agent and no tokens.

The image is uploaded to ComfyUI, which cuts out the background (BiRefNet),
makes the shape and paints it (TRELLIS.2, the "Pixal3D & TRELLIS.2: Image to
Model" template with TRELLIS.2 on), and saves a GLB with vertex colours. The
raw mesh is huge (millions of triangles): mesh_finish turns it into a game
model. Needs the TRELLIS.2 models in ComfyUI (see ARCHITECTURE.md).

Parameters (one name=value per line):
  image=  required: a .png, .jpg or .webp inside the project, one object on a plain background
  res=    detail: 512, 1024 or 1536 (default 1024; 1536 needs more GPU memory)
  seed=   random if not given; always recorded
  name=   the file name (default: the image's name)
  out=    the project folder for the raw .glb (default assets/models/raw)

Writes <out>/<name>.glb and a sidecar <name>.json (image, seed, res, models,
the graph queued).
"""

import copy
import json
import random
import re
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

from app.adapters.base import RunResult, make_result
from app.tools import comfyui
from app.tools.base import EXIT_BAD_INPUT, ParamError, number_param, parse_params

PARAMS = ("image", "res", "seed", "name", "out")
IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".webp")
RESOLUTIONS = (512, 1024, 1536)
SAVE_NODE = "300"


class Model3D(comfyui.ComfyUI):
    name = "model3d"

    def configure(self, entry: dict) -> None:
        super().configure(entry)
        self.out_dir = str(entry.get("out") or "assets/models/raw")

    def command_line(self, text: str, workdir: Path) -> str:
        return _describe(self.url, self._job(parse_params(text), workdir))

    def run(self, text: str, workdir: Path) -> RunResult:
        started = datetime.now(timezone.utc)
        try:
            job = self._job(parse_params(text), workdir)
        except ParamError as exc:
            result = make_result(self.name, started, EXIT_BAD_INPUT, "", str(exc))
            result.command = "ComfyUI (not queued: bad input)"
            return result
        try:
            saved = self._make(job, workdir)
            result = make_result(self.name, started, 0, f"Saved {saved}", "")
        except comfyui._Failed as exc:
            result = make_result(self.name, started, exc.exit_code, "", str(exc))
        result.command = _describe(self.url, job)
        return result

    def _job(self, params: dict[str, str], workdir: Path) -> dict:
        params = dict(params)
        unknown = [name for name in params if name not in PARAMS]
        if unknown:
            raise ParamError(f"Unknown parameter {', '.join(unknown)}: use {', '.join(PARAMS)}")
        image = params.get("image", "").strip()
        if not image:
            raise ParamError("image= is required: the picture to turn into a model")
        path = (workdir / image).resolve()
        if path.suffix.lower() not in IMAGE_TYPES or not path.is_relative_to(workdir.resolve()):
            raise ParamError(f"image={image} must be a {', '.join(IMAGE_TYPES)} file inside the project")
        if not path.is_file():
            raise ParamError(f"image={image} does not exist")
        res = number_param(params, "res", 1024, 512, 1536)
        if res not in RESOLUTIONS:
            raise ParamError(f"res must be one of {', '.join(map(str, RESOLUTIONS))}")
        seed = number_param(params, "seed", random.randrange(2**31), 0, 2**31 - 1)
        name = params.get("name", "").strip() or path.stem
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,60}", name):
            raise ParamError(f"name={name}: use letters, digits, _ and - only")
        out = params.get("out", "").strip() or self.out_dir
        if not (workdir / out).resolve().is_relative_to(workdir.resolve()):
            raise ParamError(f"out={out} must be a folder inside the project")
        return {"image": path, "image_rel": path.relative_to(workdir.resolve()).as_posix(),
                "res": res, "seed": seed, "name": name, "out": Path(out).as_posix()}

    def _make(self, job: dict, workdir: Path) -> str:
        """Upload, queue, wait, fetch the GLB, write it and its sidecar. Raises _Failed."""
        uploaded = self._upload(job["image"])
        graph = trellis_graph(uploaded, job["res"], job["seed"], f"hub/{job['name']}")
        queued = self._post("/prompt", {"prompt": graph, "client_id": str(uuid.uuid4())})
        prompt_id = queued.get("prompt_id")
        if not prompt_id:
            raise comfyui._Failed(f"ComfyUI did not queue the workflow: {json.dumps(queued)[:2000]}")
        entry = self._wait(prompt_id)
        files = (entry.get("outputs") or {}).get(SAVE_NODE, {}).get("3d") or []
        if not files:
            raise comfyui._Failed("ComfyUI finished but saved no 3D file")
        out = workdir / job["out"]
        out.mkdir(parents=True, exist_ok=True)
        glb = out / f"{job['name']}.glb"
        glb.write_bytes(self._get_bytes("/view?" + urllib.parse.urlencode(
            {k: files[0].get(k, "") for k in ("filename", "subfolder", "type")})))
        sidecar = {"image": job["image_rel"], "seed": job["seed"], "res": job["res"],
                   "model": comfyui._models(graph), "comfyui": self.url, "prompt_id": prompt_id,
                   "glb": glb.relative_to(workdir).as_posix(), "graph": graph}
        (out / f"{job['name']}.json").write_text(json.dumps(sidecar, indent=2), encoding="utf-8")
        return glb.relative_to(workdir).as_posix()

    def _upload(self, image: Path) -> str:
        """Send the image to ComfyUI's input folder; its name there."""
        boundary = uuid.uuid4().hex
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{image.name}\"\r\n"
                "Content-Type: application/octet-stream\r\n\r\n").encode() + image.read_bytes() + (
                f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"subfolder\"\r\n\r\nhub"
                f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"overwrite\"\r\n\r\ntrue"
                f"\r\n--{boundary}--\r\n").encode()
        request = urllib.request.Request(f"{self.url}/upload/image", data=body,
                                         headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        answer = json.loads(self._open(request))
        return f"{answer['subfolder']}/{answer['name']}" if answer.get("subfolder") else answer["name"]


def trellis_graph(image: str, res: int, seed: int, prefix: str) -> dict:
    """ComfyUI's TRELLIS.2 template as an API graph, TRELLIS.2 switched on,
    ending at vertex colours (PaintMesh) instead of its remesh/bake tail,
    which mesh_finish does in Blender."""
    def sample(model, cond, latent, seed, steps, cfg, scheduler="normal"):
        return {"class_type": "KSampler", "inputs": {
            "model": model, "positive": [cond, 0], "negative": [cond, 1], "latent_image": latent,
            "seed": seed, "steps": steps, "cfg": cfg, "sampler_name": "euler",
            "scheduler": scheduler, "denoise": 1}}

    graph = {
        "15": {"class_type": "CLIPVisionLoader", "inputs": {"clip_name": "dino_v3_L_naf_fp32.safetensors"}},
        "40": {"class_type": "UNETLoader", "inputs": {"unet_name": "trellis_2_int8_convrot.safetensors",
                                                      "weight_dtype": "default"}},
        "117": {"class_type": "VAELoader", "inputs": {"vae_name": "trellis_2_shape_vae_bf16.safetensors"}},
        "118": {"class_type": "VAELoader", "inputs": {"vae_name": "trellis_2_texture_vae_bf16.safetensors"}},
        "193": {"class_type": "LoadBackgroundRemovalModel", "inputs": {"bg_removal_name": "birefnet.safetensors"}},
        "122": {"class_type": "LoadImage", "inputs": {"image": image}},
        "192": {"class_type": "RemoveBackground", "inputs": {"bg_removal_model": ["193", 0], "image": ["122", 0]}},
        "312": {"class_type": "ImageCropToMask", "inputs": {
            "images": ["122", 0], "masks": ["192", 0], "width": 1024, "height": 1024,
            "pad_factor": 1.1, "grow_mask": 0, "background": "#000000"}},
        "299": {"class_type": "Trellis2Conditioning", "inputs": {"clip_vision_model": ["15", 0], "image": ["312", 0]}},
        "199": {"class_type": "CFGOverride", "inputs": {"model": ["40", 0], "cfg": 1, "start_percent": 0.667,
                                                        "end_percent": 1}},
        "125": {"class_type": "RescaleCFG", "inputs": {"model": ["199", 0], "multiplier": 0.7}},
        "108": {"class_type": "ModelSamplingSD3", "inputs": {"model": ["125", 0], "shift": 5}},
        "279": {"class_type": "CFGOverride", "inputs": {"model": ["40", 0], "cfg": 1, "start_percent": 0.769,
                                                        "end_percent": 1}},
        "126": {"class_type": "RescaleCFG", "inputs": {"model": ["279", 0], "multiplier": 0.5}},
        "87": {"class_type": "EmptyTrellis2LatentStructure", "inputs": {"batch_size": 1}},
        "3": sample(["108", 0], "299", ["87", 0], seed, 12, 7.5),
        "119": {"class_type": "VaeDecodeStructureTrellis2", "inputs": {"samples": ["3", 0], "vae": ["117", 0],
                                                                       "resolution": "32"}},
        "91": {"class_type": "Trellis2ShapeStage", "inputs": {"positive": ["299", 0], "negative": ["299", 1],
                                                              "voxel": ["119", 0]}},
        "18": sample(["126", 0], "91", ["91", 2], seed, 20, 7.5),
        "94": {"class_type": "Trellis2UpsampleStage", "inputs": {
            "positive": ["91", 0], "negative": ["91", 1], "shape_latent": ["18", 0], "vae": ["117", 0],
            "target_resolution": res}},
        "23": sample(["126", 0], "94", ["94", 2], seed, 12, 7.5, "simple"),
        "92": {"class_type": "VaeDecodeShapeTrellis", "inputs": {"samples": ["23", 0], "vae": ["117", 0]}},
        "98": {"class_type": "Trellis2TextureStage", "inputs": {"positive": ["94", 0], "negative": ["94", 1],
                                                                "shape_latent": ["23", 0]}},
        "12": sample(["40", 0], "98", ["98", 2], seed + 1, 12, 1),
        "93": {"class_type": "VaeDecodeTextureTrellis", "inputs": {"samples": ["12", 0], "vae": ["118", 0],
                                                                   "shape_subdivides": ["92", 1]}},
        "252": {"class_type": "PaintMesh", "inputs": {"mesh": ["92", 0], "voxel_colors": ["93", 0]}},
        SAVE_NODE: {"class_type": "SaveGLB", "inputs": {"mesh": ["252", 0], "filename_prefix": prefix}},
    }
    return copy.deepcopy(graph)


def _describe(url: str, job: dict) -> str:
    return (f"POST {url}/prompt TRELLIS.2 image={job['image_rel']} res={job['res']} seed={job['seed']} "
            f"-> {job['out']}/{job['name']}.glb")
