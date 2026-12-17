"""Hullyeah: game-ready meshes and collision hulls, no GPU (MT6, 2026-12-17).

Hullyeah (github.com/wrong-nebula/hullyeah, MIT or Apache-2.0) is a mesh
conditioner: one Rust program, a pipeline script in, a GLB out. The hub runs
a fixed recipe, so no agent writes its scripts. Two modes:

  mode=full (default)  a raw mesh -> a game model, like mesh_finish but in
      seconds: clean up, voxel remesh, reduce to the triangle budget, UV
      unwrap, bake a texture, two LODs (1/2 and 1/4) and convex collision
      hulls, all in assets/models/<name>.glb (hulls as UCX_<name>_NN, the
      Unreal convention), with Hullyeah's preview in assets/previews/.
      Reads every .glb in assets/models/raw (or file=).
  mode=collision       collision hulls for a finished model, in
      assets/models/<name>_collision.glb beside it; the model is not touched.
      Reads every .glb in assets/models (or file=). Hullyeah can't read a
      texture embedded in another program's GLB, so this mode makes no LODs.

Size cap: Hullyeah slowed to minutes per step, or stalled, on meshes much
over 200,000 triangles in the trial (.ai/plans/mesh-tools.md), so the hub
reads the mesh's triangle count first, in both modes, and refuses a bigger one, naming
mesh_finish (Blender) instead. The cap is `max_input_tris` in the tool's
capabilities.yaml entry.

Parameters (one name=value per line):
  file=    one .glb inside the project
  mode=    full or collision
  tris=    full: triangle budget for LOD0, 100-200000 (default 5000)
  tex=     full: texture size in pixels, 256-4096 (default 1024)
  voxels=  full: remesh detail, voxels across the longest side, 32-400 (default 200)
  hulls=   most convex hulls, 1-64 (default 32)
"""

import json
import os
import re
import shutil
import struct
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from app.adapters.base import RunResult, make_result, run_command
from app.tools.base import EXIT_BAD_INPUT, ParamError, Tool, number_param, parse_params, source_files

RAW_DIR = "assets/models/raw"
MODEL_DIR = "assets/models"
PREVIEW_DIR = "assets/previews"
COLLISION = "_collision"
STAGE = ".hullyeah-run-"         # a run's own folder for collision exports, removed after
DEFAULT_MAX_TRIS = 200_000
MODES = ("full", "collision")
INSPECT_TIMEOUT_S = 120

FULL = ('{v} = load("{src}") | weld(eps=1e-4) | repair_non_manifold() | prune_small(min_ratio=0.01)'
        ' | fix_normals() | voxel_remesh(res={voxels}, smooth=2, project=true)\n'
        'game = {v} | decimate(tris={tris}) | uv_pack(angle=45, margin=0.01)'
        ' | bake_maps(res={tex}, samples=16, ao="sdf") | lod(0.5, 0.25){hulls}')
HULLS = ' | decompose(max_hulls={hulls}, concavity=0.05, max_verts=32, per_part=false)'
ONLY_HULLS = '{v} = load("{src}"){hulls}'


class Hullyeah(Tool):
    name = "hullyeah"
    looked_at = True                # IP3: its steps stop for Dan's check when later steps use them
    executable = "hullyeah"         # capabilities.yaml `executable` gives the full path
    max_tris = DEFAULT_MAX_TRIS

    def configure(self, entry: dict) -> None:
        super().configure(entry)
        cap = entry.get("max_input_tris")
        if isinstance(cap, int) and cap > 0:
            self.max_tris = cap

    def commands(self, params: dict[str, str], workdir: Path) -> list[list[str]]:
        return [args for args, _, _ in self._plan(params, workdir)]

    def run(self, text: str, workdir: Path) -> RunResult:
        """Check every mesh's size, then run the recipe on each. In collision
        mode Hullyeah's GLB (the model plus its hulls) is cut down to the hulls."""
        started = datetime.now(timezone.utc)
        try:
            planned = self._plan(parse_params(text), workdir)
            for _, source, _ in planned:
                self._check_size(source, workdir)
        except ParamError as exc:
            result = make_result(self.name, started, EXIT_BAD_INPUT, "", str(exc))
            result.command = f"{self.executable} (not run: bad input)"
            return result
        stage = None
        try:
            if any(cut is not None for _, _, cut in planned):
                # Collision exports go to a folder of this run's own first.
                stage = Path(tempfile.mkdtemp(prefix=STAGE, dir=workdir))
                planned = self._plan(parse_params(text), workdir, stage.name)
            for args, _, _ in planned:      # Hullyeah doesn't make missing folders
                for flag in ("--glb", "--render"):
                    (workdir / args[args.index(flag) + 1]).parent.mkdir(parents=True, exist_ok=True)
            staged = [cut for _, _, cut in planned if cut is not None]
            result = self.run_commands([args for args, _, _ in planned], workdir, started)
            if result.exit_code != 0 or not staged:
                return result
            # Every export is cut down to its hulls before any goes into place.
            for temp, final, asset in staged:
                try:
                    keep_only_hulls(workdir / temp, asset)
                except (OSError, ValueError) as exc:
                    return _not_saved(result, f"Could not keep the hulls of {final}: {exc}")
            for temp, final, _ in staged:
                try:
                    os.replace(workdir / temp, workdir / final)
                except OSError as exc:
                    return _not_saved(result, f"Could not save {final}: {exc}")
            return result
        except OSError as exc:
            return make_result(self.name, started, 1, "", f"Could not prepare the run: {exc}")
        finally:
            if stage is not None:
                shutil.rmtree(stage, ignore_errors=True)

    def _plan(self, params: dict[str, str], workdir: Path,
              stage: str = f"{STAGE}*") -> list[tuple[list[str], Path, tuple | None]]:
        """Per mesh: the eval arguments, the source, and (collision mode) the
        export in the run's own folder `stage`, its final path and the asset
        name its hulls carry."""
        params = dict(params)
        mode = (params.pop("mode", "full").strip().lower() or "full")
        if mode not in MODES:
            raise ParamError(f"mode={mode} must be full or collision")
        full = mode == "full"
        if full:
            sources = source_files(params.pop("file", ""), workdir, RAW_DIR, ".glb",
                                   " (model3d puts raw meshes there)")
            tris = number_param(params, "tris", 5000, 100, 200000)
            tex = number_param(params, "tex", 1024, 256, 4096)
            voxels = number_param(params, "voxels", 200, 32, 400)
        else:
            chosen = params.pop("file", "")
            sources = [s for s in source_files(chosen, workdir, MODEL_DIR, ".glb")
                       if chosen or not s.stem.endswith(COLLISION)]
            if not sources:
                raise ParamError(f"There are no models in {MODEL_DIR}/ to make collision hulls for")
        hulls = HULLS.format(hulls=number_param(params, "hulls", 32, 1, 64))
        if params:
            allowed = "file, mode, tris, tex, voxels or hulls" if full else "file, mode or hulls"
            raise ParamError(f"Unknown parameter {', '.join(params)}: use {allowed}")

        planned = []
        for source in sources:
            src = source.relative_to(workdir).as_posix()
            if '"' in src:
                raise ParamError(f"{src}: a file name with a double quote can't go in a Hullyeah script")
            v = asset_name(source.stem)
            if full:
                script = FULL.format(v=v, src=src, voxels=voxels, tris=tris, tex=tex, hulls=hulls)
                out, preview, cut = f"{MODEL_DIR}/{source.stem}.glb", f"{PREVIEW_DIR}/{source.stem}.png", None
                if (workdir / out).resolve() == source.resolve():
                    raise ParamError(f"file={src} is where full mode writes its result: full mode is for raw "
                                     f"meshes in {RAW_DIR}/; for a finished model use mode=collision")
            else:
                script = ONLY_HULLS.format(v=v, src=src, hulls=hulls)
                name = f"{source.stem}{COLLISION}"
                folder = source.parent.relative_to(workdir).as_posix()
                final = f"{folder}/{name}.glb"
                out = f"{stage}/{name}.glb"
                preview, cut = f"{PREVIEW_DIR}/{name}.png", (out, final, v)
            planned.append((["eval", "--json", "-q", "-e", script, "--glb", out, "--render", preview],
                            source, cut))
        return planned

    def _check_size(self, source: Path, workdir: Path) -> None:
        """Raise ParamError when Hullyeah can't read the mesh, or it is over the cap."""
        src = source.relative_to(workdir).as_posix()
        got = run_command(self.name, self.executable, ["inspect", "--json", src], workdir, INSPECT_TIMEOUT_S)
        if got.exit_code != 0:
            raise ParamError(f"Hullyeah could not read {src}: {(got.stderr or got.stdout).strip()[:300]}")
        tris = triangle_count(got.stdout)
        if tris is None:
            raise ParamError(f"Hullyeah gave no triangle count for {src}")
        if tris > self.max_tris:
            raise ParamError(f"{src} has {tris:,} triangles. Hullyeah is for meshes up to "
                             f"{self.max_tris:,} (it slows or stalls on bigger ones): use mesh_finish "
                             "(Blender) for this one, then hullyeah mode=collision for its hulls.")


def _not_saved(result: RunResult, problem: str) -> RunResult:
    result.exit_code = 1
    result.stderr = f"{result.stderr}\n{problem}. No collision file was saved.".strip()
    return result


def asset_name(stem: str) -> str:
    """The script name for a mesh; Hullyeah names the GLB's nodes after it."""
    name = re.sub(r"\W", "_", stem, flags=re.ASCII).strip("_") or "model"
    return name if name[0].isalpha() else f"m_{name}"


def triangle_count(inspect_output: str) -> int | None:
    """`tris` from `hullyeah inspect --json`; None when it isn't there."""
    try:
        tris = json.loads(inspect_output).get("tris")
    except (ValueError, AttributeError):
        return None
    return tris if isinstance(tris, int) else None


def keep_only_hulls(path: Path, asset: str) -> None:
    """Rewrite a GLB so its scene holds only the asset's hull nodes,
    UCX_<asset>_NN (the model's own copy, which Hullyeah exports too, is
    dropped from the scene, even when its own name starts with UCX_).
    Raises ValueError when the file is not a GLB or has no hulls."""
    data = path.read_bytes()
    if len(data) < 20 or data[:4] != b"glTF":
        raise ValueError("not a GLB file")
    length, kind = struct.unpack("<I4s", data[12:20])
    if kind != b"JSON":
        raise ValueError("no JSON chunk")
    gltf = json.loads(data[20:20 + length])
    rest = data[20 + length:]
    nodes = gltf.get("nodes", [])
    hull = re.compile(rf"UCX_{re.escape(asset)}_\d+")
    hulls = [i for i, node in enumerate(nodes) if hull.fullmatch(str(node.get("name", "")))]
    if not hulls:
        raise ValueError("Hullyeah made no hulls")
    for scene in gltf.get("scenes", []):
        scene["nodes"] = hulls
    text = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    text += b" " * (-len(text) % 4)
    body = struct.pack("<I4s", len(text), b"JSON") + text + rest
    path.write_bytes(data[:8] + struct.pack("<I", 12 + len(body)) + body)
