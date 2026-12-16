"""Trial prep, run inside Blender (trial.py prep).

For every input: its exact bounding box and 5000 random vertex positions
(inputs/<name>.samples.json), for the size and shape checks. For each
derived input: the source decimated to a triangle count and saved as
inputs/<name>.glb, the same start for both arms.
"""

import json
import random
import sys
from pathlib import Path

import bpy
import numpy as np

job = json.loads(Path(sys.argv[sys.argv.index("--") + 1]).read_text(encoding="utf-8"))
INPUTS = Path(job["inputs"])


def load(path: Path) -> list:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=str(path))
    return [o for o in bpy.context.scene.objects if o.type == "MESH"]


def world_verts(objs: list) -> np.ndarray:
    parts = []
    for o in objs:
        n = len(o.data.vertices)
        co = np.empty(n * 3, dtype=np.float64)
        o.data.vertices.foreach_get("co", co)
        co = co.reshape(n, 3)
        m = np.array(o.matrix_world)
        parts.append(co @ m[:3, :3].T + m[:3, 3])
    return np.concatenate(parts) if parts else np.zeros((0, 3))


def tris(objs: list) -> int:
    return sum(sum(len(p.vertices) - 2 for p in o.data.polygons) for o in objs)


def sample(name: str) -> None:
    objs = load(INPUTS / f"{name}.glb")
    v = world_verts(objs)
    pick = v[random.Random(42).sample(range(len(v)), min(5000, len(v)))]
    out = {"bbox_min": v.min(0).tolist(), "bbox_max": v.max(0).tolist(), "tris": tris(objs),
           "points": np.round(pick, 6).tolist()}
    (INPUTS / f"{name}.samples.json").write_text(json.dumps(out), encoding="utf-8")
    print(f"TRIAL: {name}: {out['tris']} tris, size {np.round(v.max(0) - v.min(0), 4).tolist()} m")


def derive(name: str, source: str, target: int, remesh: bool) -> None:
    objs = load(INPUTS / f"{source}.glb")
    bpy.ops.object.select_all(action="DESELECT")
    for o in objs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = objs[0]
    if len(objs) > 1:
        bpy.ops.object.join()
    obj = bpy.context.view_layer.objects.active
    # remesh: one clean surface first, like the hub's mesh_finish (a plain
    # decimate of raw topology stalls far above a small target).
    if remesh:
        mod = obj.modifiers.new("remesh", "REMESH")
        mod.mode, mod.voxel_size = "VOXEL", max(obj.dimensions) / 250
        bpy.ops.object.modifier_apply(modifier=mod.name)
    for _ in range(6):              # a collapse stalls on raw topology; passes go further
        now = tris([obj])
        if now <= target * 1.1:
            break
        mod = obj.modifiers.new("decimate", "DECIMATE")
        mod.ratio = target / now
        bpy.ops.object.modifier_apply(modifier=mod.name)
        if tris([obj]) > now * 0.95:  # no real progress
            break
    bpy.ops.export_scene.gltf(filepath=str(INPUTS / f"{name}.glb"), export_format="GLB", use_selection=True,
                              export_vertex_color="ACTIVE")       # keep the raw colours
    print(f"TRIAL: {name}: {tris([obj])} tris from {source}")


for j in job["jobs"]:
    if j.get("from"):
        derive(j["name"], j["from"], j["tris"], bool(j.get("remesh")))
for j in job["jobs"]:
    sample(j["name"])
