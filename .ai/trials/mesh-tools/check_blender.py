"""The shared check of one trial run, run inside Blender (trial.py check).

The same script for both arms: it imports the run's GLBs, measures them
against the task's `check` numbers in tasks.yaml, and renders one contact
sheet with the same camera, light and size for every run. Writes the
report JSON and the sheet PNG named in the job file.
"""

import json
import math
import sys
from pathlib import Path

import bmesh
import bpy
import numpy as np
from mathutils import Matrix, Vector
from mathutils.bvhtree import BVHTree

sys.path.insert(0, str(Path(__file__).resolve().parent))
import measures  # noqa: E402

job = json.loads(Path(sys.argv[sys.argv.index("--") + 1]).read_text(encoding="utf-8"))
SPEC, ROOT = job["check"], Path(job["out_root"])
report = {"pass": False, "checks": [], "numbers": {}, "error": None}
TILE = 512


def add(name: str, ok: bool, value=None, need=None) -> bool:
    report["checks"].append({"name": name, "ok": bool(ok), "value": value, "need": need})
    return bool(ok)


def num(name: str, value) -> None:
    report["numbers"][name] = value


# --- scene helpers ---------------------------------------------------------

def reset() -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)


def import_glb(path: Path) -> list:
    before = set(bpy.context.scene.objects)
    bpy.ops.import_scene.gltf(filepath=str(path))
    return [o for o in bpy.context.scene.objects if o not in before]


def meshes(objs: list) -> list:
    return [o for o in objs if o.type == "MESH"]


def tri_count(objs: list) -> int:
    return sum(sum(len(p.vertices) - 2 for p in o.data.polygons) for o in meshes(objs))


def world_bmesh(objs: list, weld: bool = True) -> bmesh.types.BMesh:
    """All meshes of objs in one bmesh, in world space, as they are evaluated."""
    bm = bmesh.new()
    dg = bpy.context.evaluated_depsgraph_get()
    for o in meshes(objs):
        ev = o.evaluated_get(dg)
        me = ev.to_mesh()
        me.transform(o.matrix_world)
        bm.from_mesh(me)
        ev.to_mesh_clear()
    # GLB stores flat-shaded faces with their own copies of shared vertices;
    # weld them back (1 micrometre) or every hard edge would count as open.
    # The vertex order of an unwelded mesh is kept for the rig's frame-to-frame
    # comparisons (weld=False there).
    if weld:
        bmesh.ops.remove_doubles(bm, verts=bm.verts[:], dist=1e-6)
    bm.verts.ensure_lookup_table()
    return bm


def coords(bm) -> np.ndarray:
    return np.array([v.co[:] for v in bm.verts]) if bm.verts else np.zeros((0, 3))


def watertight(bm) -> tuple[bool, int]:
    bad = sum(1 for e in bm.edges if len(e.link_faces) != 2)
    return bad == 0 and len(bm.faces) > 0, bad


def convex_hull_bm(points) -> bmesh.types.BMesh:
    bm = bmesh.new()
    for p in points:
        bm.verts.new(p)
    if len(bm.verts) >= 4:
        res = bmesh.ops.convex_hull(bm, input=bm.verts[:])
        bmesh.ops.delete(bm, geom=list(set(res["geom_interior"]) | set(res["geom_unused"])), context="VERTS")
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    return bm


# --- rendering -------------------------------------------------------------

VIEWS = {"front": (0, -1, 0.0001), "side": (1, 0, 0.0001), "top": (0.0001, -0.0001, 1),
         "three_quarter": (1, -1, 0.7)}


def setup_render() -> None:
    scene = bpy.context.scene
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.render.resolution_x = scene.render.resolution_y = TILE
    scene.render.image_settings.file_format = "PNG"
    scene.display.shading.light = "STUDIO"
    scene.display.shading.show_cavity = True
    scene.display.shading.show_object_outline = True
    if scene.world is None:
        scene.world = bpy.data.worlds.new("trial")
    scene.world.color = (0.82, 0.83, 0.85)
    if scene.camera is None:
        cam = bpy.data.objects.new("trial_cam", bpy.data.cameras.new("trial_cam"))
        scene.collection.objects.link(cam)
        scene.camera = cam
    scene.camera.data.type = "ORTHO"


def bbox_of(objs: list) -> tuple[Vector, float]:
    pts = coords(world_bmesh(objs))
    if not len(pts):
        return Vector((0, 0, 0)), 1.0
    lo, hi = pts.min(0), pts.max(0)
    return Vector(((lo + hi) / 2).tolist()), max(float(np.linalg.norm(hi - lo)) / 2, 1e-6)


def render(objs: list, view: str, color: str, path: Path, frame: tuple | None = None) -> None:
    """One tile: only objs visible, camera fitted to `frame` (centre, radius) or to objs."""
    scene = bpy.context.scene
    for o in scene.objects:
        o.hide_render = o.type == "MESH" and o not in objs
    centre, r = frame or bbox_of(objs)
    d = Vector(VIEWS[view]).normalized()
    cam = scene.camera
    cam.location = centre + d * r * 4
    cam.rotation_euler = (-d).to_track_quat("-Z", "Y").to_euler()
    cam.data.ortho_scale = r * 2.3
    cam.data.clip_end = r * 10
    scene.display.shading.color_type = color
    scene.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)


def sheet(tiles: list[list[Path | None]], out: Path) -> None:
    """Grid of rendered tiles (rows of paths; None = blank) into one PNG."""
    rows, cols = len(tiles), max(len(r) for r in tiles)
    canvas = np.ones((rows * TILE, cols * TILE, 4), dtype=np.float32)
    for i, row in enumerate(tiles):
        for j, p in enumerate(row):
            if p is None or not Path(p).exists():
                continue
            img = bpy.data.images.load(str(p))
            px = np.empty(img.size[0] * img.size[1] * 4, dtype=np.float32)
            img.pixels.foreach_get(px)
            px = px.reshape(img.size[1], img.size[0], 4)[:TILE, :TILE]
            y0 = (rows - 1 - i) * TILE           # Blender images start at the bottom
            canvas[y0:y0 + px.shape[0], j * TILE:j * TILE + px.shape[1]] = px
            bpy.data.images.remove(img)
    out_img = bpy.data.images.new("sheet", cols * TILE, rows * TILE, alpha=True)
    out_img.pixels.foreach_set(canvas.ravel())
    out_img.filepath_raw = str(out)
    out_img.file_format = "PNG"
    out_img.save()


def tile_path(name: str) -> Path:
    return Path(job["sheet"]).with_name(f"tile_{name}.png")


# --- checks per task kind --------------------------------------------------

def check_part() -> None:
    path = ROOT / job["outputs"][0]
    if not add("output exists", path.exists(), path.name):
        return
    objs = import_glb(path)
    bm = world_bmesh(objs)
    pts = coords(bm)
    if not add("has a mesh", len(pts) > 0):
        return
    lo, hi = pts.min(0), pts.max(0)
    size = ((hi - lo) * 1000).round(2).tolist()
    tol = SPEC["size_tol_mm"]
    add("size (mm, X Y Z)", all(abs(a - b) <= tol for a, b in zip(size, SPEC["size_mm"])), size, SPEC["size_mm"])
    closed, bad = watertight(bm)
    add("watertight", closed, f"{bad} open or non-manifold edges", 0)
    bm.verts.index_update()
    pieces = measures.shells([[v.index for v in f.verts] for f in bm.faces])
    add("one solid", pieces == 1, pieces, 1)
    vol = abs(bm.calc_volume()) * 1e9
    want = SPEC["volume_mm3"]
    add("volume (mm3)", closed and abs(vol - want) <= want * SPEC["volume_tol"], round(vol), want)
    num("tris", tri_count(objs))
    tree = BVHTree.FromBMesh(bm)
    for ray in SPEC["rays"]:
        origin = Vector(lo.tolist()) + Vector(ray["origin"]) / 1000
        hit = tree.ray_cast(origin, Vector(ray["dir"]).normalized())
        dist = None if hit[0] is None else round(hit[3] * 1000, 2)
        if ray.get("miss"):
            add(f"ray: {ray['name']}", dist is None, dist, "no hit")
        else:
            add(f"ray: {ray['name']}", dist is not None and abs(dist - ray["hit"]) <= SPEC["ray_tol_mm"],
                dist, ray["hit"])
    setup_render()
    for v in VIEWS:
        render(objs, v, "MATERIAL", tile_path(v))
    sheet([[tile_path("front"), tile_path("side")], [tile_path("top"), tile_path("three_quarter")]],
          Path(job["sheet"]))


def uv_check(obj) -> tuple[bool, float, bool]:
    """(UVs inside 0-1, overlap share on a 512 raster, has UVs)."""
    me = obj.data
    if not me.uv_layers.active:
        return False, 1.0, False
    me.calc_loop_triangles()
    uv = np.array([d.uv[:] for d in me.uv_layers.active.data])
    inside = bool(((uv >= -1e-4) & (uv <= 1 + 1e-4)).all())
    n = 512
    cover = np.zeros((n, n), dtype=np.int32)
    for tri in me.loop_triangles:
        a, b, c = (uv[i] * n for i in tri.loops)
        x0, y0 = np.floor(np.minimum(np.minimum(a, b), c)).astype(int).clip(0, n - 1)
        x1, y1 = np.ceil(np.maximum(np.maximum(a, b), c)).astype(int).clip(0, n - 1)
        xs, ys = np.meshgrid(np.arange(x0, x1 + 1) + 0.5, np.arange(y0, y1 + 1) + 0.5)
        den = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
        if abs(den) < 1e-12:
            continue
        w1 = ((b[1] - c[1]) * (xs - c[0]) + (c[0] - b[0]) * (ys - c[1])) / den
        w2 = ((c[1] - a[1]) * (xs - c[0]) + (a[0] - c[0]) * (ys - c[1])) / den
        inside_px = (w1 >= 0) & (w2 >= 0) & (w1 + w2 <= 1)
        cover[y0:y1 + 1, x0:x1 + 1] += inside_px
    used = (cover >= 1).sum()
    return inside, float((cover >= 2).sum() / used) if used else 1.0, True


def has_texture(obj) -> bool:
    for slot in obj.material_slots:
        mat = slot.material
        if mat and mat.use_nodes and any(nd.type == "TEX_IMAGE" and nd.image for nd in mat.node_tree.nodes):
            return True
    return False


def hull_planes(points) -> list[tuple[Vector, Vector]]:
    bm = convex_hull_bm(points)
    planes = [(f.normal.copy(), f.verts[0].co.copy()) for f in bm.faces]
    bm.free()
    return planes


def check_condition() -> None:
    paths = [ROOT / o for o in job["outputs"]]
    missing = [p.name for p in paths if not p.exists()]
    if not add("outputs exist", not missing, missing or "all four", "all four"):
        return
    *lod_paths, hull_path = paths
    lods = [import_glb(p) for p in lod_paths]
    in_hull_file = meshes(import_glb(hull_path))
    for i, (objs, budget) in enumerate(zip(lods, SPEC["budgets"])):
        t = tri_count(objs)
        add(f"lod{i} tris", SPEC["min_fraction"] * budget <= t <= budget, t, f"{int(SPEC['min_fraction'] * budget)}-{budget}")
    lod0 = meshes(lods[0])
    if not add("lod0 has a mesh", bool(lod0)):
        return
    inside, overlap, has_uv = uv_check(lod0[0]) if len(lod0) == 1 else (False, 1.0, False)
    add("lod0 is one mesh with UVs", has_uv, len(lod0), 1)
    add("lod0 UVs inside 0-1", inside)
    add("lod0 UV overlap", overlap <= SPEC["uv_overlap_max"], round(overlap, 4), SPEC["uv_overlap_max"])
    add("lod0 has a baked texture", any(has_texture(o) for o in lod0))
    raw = json.loads(Path(job["samples"]).read_text(encoding="utf-8"))
    rlo, rhi = np.array(raw["bbox_min"]), np.array(raw["bbox_max"])
    diag = float(np.linalg.norm(rhi - rlo))
    bm = world_bmesh(lod0)
    pts = coords(bm)
    lo, hi = pts.min(0), pts.max(0)
    size_err = float(np.max(np.abs((hi - lo) - (rhi - rlo)) / (rhi - rlo)))
    shift = float(np.linalg.norm((hi + lo) / 2 - (rhi + rlo) / 2) / diag)
    add("lod0 size vs raw", size_err <= SPEC["size_tol"] and shift <= SPEC["size_tol"],
        {"size_err": round(size_err, 4), "centre_shift": round(shift, 4)}, SPEC["size_tol"])
    tree = BVHTree.FromBMesh(bm)
    for i, objs in enumerate(lods):
        # each LOD against the raw mesh; lower LODs may be coarser (x2, x4)
        lod_bm = bm if i == 0 else world_bmesh(meshes(objs))
        lod_pts = coords(lod_bm)
        if not len(lod_pts):
            add(f"lod{i} shape vs raw", False, "no mesh")
            continue
        llo, lhi = lod_pts.min(0), lod_pts.max(0)
        if i:
            err = float(np.max(np.abs((lhi - llo) - (rhi - rlo)) / (rhi - rlo)))
            size_limit = SPEC["size_tol"] * (1, 2, 4)[i]   # coarser LODs lose thin edges
            add(f"lod{i} size vs raw", err <= size_limit, round(err, 4), size_limit)
        lod_tree = tree if i == 0 else BVHTree.FromBMesh(lod_bm)
        dists = [lod_tree.find_nearest(Vector(p))[3] for p in raw["points"]]
        dists = np.array([d for d in dists if d is not None]) / diag
        med = float(np.median(dists)) if len(dists) else 1.0
        limit = SPEC["fidelity_max"] * (1, 2, 4)[i]
        add(f"lod{i} shape vs raw (median distance / diagonal)", med <= limit, round(med, 5), limit)
        num(f"lod{i} p90 distance / diagonal", round(float(np.percentile(dists, 90)), 5) if len(dists) else None)
    # Unreal's convention puts UCX_* hulls beside the render mesh: only an
    # object the model's size is excused as that mesh; all others are hulls.
    sizes = [(o.name, list(o.dimensions)) for o in in_hull_file]
    hull_names, companions = measures.split_collision(sizes, (hi - lo).tolist(), SPEC["size_tol"])
    hulls = [o for o in in_hull_file if o.name in hull_names]
    num("render mesh beside the hulls", companions)
    add("hull count", 1 <= len(hulls) <= SPEC["max_hulls"], len(hulls), f"1-{SPEC['max_hulls']}")
    convex, planes = 0, []
    for h in hulls:
        hb = world_bmesh([h])
        closed, _ = watertight(hb)
        hp = coords(hb)
        cb = convex_hull_bm(hp)
        own, full = abs(hb.calc_volume()), abs(cb.calc_volume())
        if closed and full > 0 and own / full >= 0.98:
            convex += 1
        planes.append(hull_planes(hp))
        hb.free()
        cb.free()
    add("hulls convex", hulls and convex == len(hulls), f"{convex}/{len(hulls)}", "all")
    hull_tris = []
    for h in hulls:
        hb = world_bmesh([h])
        hull_tris += [tuple(tuple(l.vert.co) for l in tri) for tri in hb.calc_loop_triangles()]
        hb.free()
    surface = measures.sample_triangles(hull_tris, 3000)
    far = measures.overreach([tree.find_nearest(Vector(p))[3] for p in surface], diag)
    add("hulls stay close to lod0 (share of hull points > 5% away)", far <= SPEC["hull_overreach_max"],
        round(far, 3), SPEC["hull_overreach_max"])
    eps = 0.005 * diag
    step = max(1, len(pts) // 3000)
    probe = [Vector(p) for p in pts[::step]]
    covered = sum(1 for p in probe if any(all((p - o).dot(n) <= eps for n, o in pl) for pl in planes if pl))
    share = covered / len(probe) if probe else 0.0
    add("hulls cover lod0", share >= SPEC["coverage_min"], round(share, 3), SPEC["coverage_min"])
    setup_render()
    for i, h in enumerate(hulls):
        h.color = (*np.random.default_rng(i).uniform(0.3, 0.95, 3), 1.0)
    frame = bbox_of(lod0)
    for v in VIEWS:
        render(lod0, v, "TEXTURE", tile_path(f"lod0_{v}"), frame)
    render(meshes(lods[1]), "three_quarter", "TEXTURE", tile_path("lod1"), frame)
    render(meshes(lods[2]), "three_quarter", "TEXTURE", tile_path("lod2"), frame)
    render(hulls, "front", "OBJECT", tile_path("hulls_front"), frame)
    render(hulls, "three_quarter", "OBJECT", tile_path("hulls_3q"), frame)
    sheet([[tile_path(f"lod0_{v}") for v in VIEWS],
           [tile_path("lod1"), tile_path("lod2"), tile_path("hulls_front"), tile_path("hulls_3q")]],
          Path(job["sheet"]))


def find_action(arm, want: str):
    for act in bpy.data.actions:
        if act.name.lower().startswith(want):
            return act
    return None


def quiet_animation() -> None:
    """No clip plays unless set_action picks it: imported NLA tracks muted,
    every object's own action cleared."""
    for o in bpy.context.scene.objects:
        ad = o.animation_data
        if ad:
            for track in ad.nla_tracks:
                track.mute = True
            ad.action = None


def set_action(arm, act) -> None:
    if arm.animation_data is None:
        arm.animation_data_create()
    ad = arm.animation_data
    ad.action = act
    if act is not None and getattr(act, "slots", None):
        # Blender 4.4+ slotted actions: play the slot made for this armature
        slot = next((sl for sl in act.slots if sl.target_id_type == "OBJECT" and arm.name in sl.name_display),
                    next((sl for sl in act.slots if sl.target_id_type == "OBJECT"), None))
        if slot is not None:
            ad.action_slot = slot
    if act is None:
        for pb in arm.pose.bones:
            pb.matrix_basis = Matrix.Identity(4)


def goto(frame: float) -> None:
    bpy.context.scene.frame_set(int(math.floor(frame)), subframe=frame - math.floor(frame))


def check_rig() -> None:
    path = ROOT / job["outputs"][0]
    if not add("output exists", path.exists(), path.name):
        return
    objs = import_glb(path)
    arms = [o for o in objs if o.type == "ARMATURE"]
    body = meshes(objs)
    if not add("has a skeleton", bool(arms)) or not add("has a mesh", bool(body)):
        return
    arm = max(arms, key=lambda a: len(a.data.bones))
    add("bones", len(arm.data.bones) >= SPEC["min_bones"], len(arm.data.bones), SPEC["min_bones"])
    bones = {b.name for b in arm.data.bones}
    total = weighted = 0
    skinned = [m for m in body if any(md.type == "ARMATURE" and md.object == arm for md in m.modifiers)]
    for m in skinned:
        names = {g.index: g.name for g in m.vertex_groups}
        for v in m.data.vertices:
            total += 1
            weighted += any(g.weight > 0 and names.get(g.group) in bones for g in v.groups)
    share = weighted / total if total else 0.0
    add("mesh skinned to the skeleton", share >= SPEC["weighted_min"], round(share, 3), SPEC["weighted_min"])
    # The glTF importer adds a hidden mesh (an Icosphere) as the bone display
    # shape: that is Blender's, not the tool's, so it is not a stray object.
    shapes = {pb.custom_shape for a in arms for pb in a.pose.bones if pb.custom_shape}
    body = [m for m in body if m not in shapes]
    stray = [m.name for m in body if m not in skinned]
    add("no stray objects", not stray, stray, "only the skinned character")
    body = skinned or body          # size, motion and pictures: the character itself
    quiet_animation()
    for in_set in arms:
        set_action(in_set, None)
    bpy.context.scene.frame_set(0)
    rest_bm = world_bmesh(body, weld=False)
    rest = coords(rest_bm)
    rlo, rhi = rest.min(0), rest.max(0)
    height = float(rhi[2] - rlo[2]) or 1.0
    raw = json.loads(Path(job["samples"]).read_text(encoding="utf-8"))
    raw_size = np.array(raw["bbox_max"]) - np.array(raw["bbox_min"])
    size_err = float(np.max(np.abs((rhi - rlo) - raw_size) / raw_size))
    add("size vs input", size_err <= 0.05, round(size_err, 4), 0.05)
    num("rest height (m)", round(height, 4))
    setup_render()
    centre = Vector(((rlo + rhi) / 2).tolist())
    frame = (centre, float(np.linalg.norm(rhi - rlo)) / 2 * 1.3)
    rows = []
    fps = bpy.context.scene.render.fps / bpy.context.scene.render.fps_base
    for want in SPEC["actions"]:
        act = find_action(arm, want)
        if not add(f"clip '{want}'", act is not None, [a.name for a in bpy.data.actions] if act is None else act.name):
            rows.append([None] * 6)
            continue
        quiet_animation()
        set_action(arm, act)
        f0, f1 = (float(f) for f in act.frame_range)
        seconds = (f1 - f0) / fps
        lo_s, hi_s = SPEC["seconds"][want]
        add(f"'{want}' length (s)", lo_s - 0.25 <= seconds <= hi_s + 0.25, round(seconds, 2), [lo_s, hi_s])
        frames = [f0 + (f1 - f0) * k / 7 for k in range(8)]      # exact first and last frames
        positions = []
        for f in frames:
            goto(f)
            positions.append(coords(world_bmesh(body, weld=False)))
        step = max(1, len(positions[0]) // 2000)       # sample the same points in every frame
        motion = measures.clip_motion([p[::step].tolist() for p in positions], height)
        add(f"'{want}' loops", motion["loop"] <= SPEC["loop_tol"], round(motion["loop"], 4), SPEC["loop_tol"])
        worst = max(float(np.max((p.max(0) - p.min(0)) / np.maximum(rhi - rlo, 1e-6))) for p in positions)
        add(f"'{want}' stays together", worst <= SPEC["explode_factor"], round(worst, 3), SPEC["explode_factor"])
        need = SPEC["motion_min"][want]
        add(f"'{want}' limbs move (relative to the body's centre)", motion["limb_motion"] >= need,
            round(motion["limb_motion"], 4), need)
        num(f"{want} travel / height", round(motion["travel"], 4))
        row = []
        for k, f in enumerate(frames[:6]):
            goto(f)
            row.append(tile_path(f"{want}_{k}"))
            render(body, "three_quarter", "MATERIAL", row[-1], frame)
        rows.append(row)
    sheet(rows, Path(job["sheet"]))


try:
    reset()
    {"part": check_part, "condition": check_condition, "rig": check_rig}[job["kind"]]()
    report["pass"] = bool(report["checks"]) and all(c["ok"] for c in report["checks"])
except Exception as exc:          # the report must still be written
    import traceback
    report["error"] = f"{type(exc).__name__}: {exc}"
    print(traceback.format_exc())
finally:
    for tile in Path(job["sheet"]).parent.glob("tile_*.png"):
        tile.unlink()
    Path(job["report"]).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print("TRIAL: check", "PASS" if report["pass"] else "FAIL", report["error"] or "")
