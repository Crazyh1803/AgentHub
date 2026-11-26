"""Runs inside Blender, not in the hub (v0.3 step 7): app/tools/blender.py
starts it with

    blender --background --factory-startup <file.blend> --python blender_hub.py -- <do> <glb> <png>

<do> is a comma list of info, preview and glb. The .blend is opened, never
saved. Each result is one line starting with "HUB " so the hub log is easy to
read; any failure exits non-zero.
"""

import math
import os
import sys

import bpy
from mathutils import Euler, Vector

PREVIEW_SIZE = 512
MARGIN = 1.3                # camera distance, relative to an edge-to-edge fit


def main() -> None:
    args = sys.argv[sys.argv.index("--") + 1:]
    # Absolute: Blender reads a relative render path against the .blend, not the cwd.
    actions, glb_path, png_path = args[0].split(","), os.path.abspath(args[1]), os.path.abspath(args[2])
    meshes = [obj for obj in bpy.context.scene.objects if obj.type == "MESH" and obj.visible_get()]
    if "info" in actions:
        info(meshes)
    if "preview" in actions:
        preview(meshes, png_path)
    if "glb" in actions:
        bpy.ops.export_scene.gltf(filepath=glb_path, export_format="GLB", export_apply=True)
        print(f"HUB glb: {glb_path}")


def info(meshes) -> None:
    depsgraph = bpy.context.evaluated_depsgraph_get()
    triangles = 0
    for obj in meshes:
        mesh = obj.evaluated_get(depsgraph).to_mesh()
        mesh.calc_loop_triangles()
        triangles += len(mesh.loop_triangles)
        obj.evaluated_get(depsgraph).to_mesh_clear()
    lo, hi = _bounds(meshes)
    size = " x ".join(f"{v:.3g}" for v in (hi - lo)) if meshes else "none"
    materials = sorted({slot.material.name for obj in meshes for slot in obj.material_slots if slot.material})
    print(f"HUB objects: {len(bpy.context.scene.objects)} ({len(meshes)} meshes)")
    print(f"HUB triangles: {triangles}")
    print(f"HUB size: {size} (scene units)")
    print(f"HUB materials: {', '.join(materials) or 'none'}")


def preview(meshes, png_path: str) -> None:
    """A Workbench render from a fixed three-quarter view, framed by a camera
    of the hub's own, on a transparent background."""
    if not meshes:
        raise SystemExit("No visible meshes to preview")
    scene = bpy.context.scene
    camera = bpy.data.objects.new("hub_preview_camera", bpy.data.cameras.new("hub_preview_camera"))
    scene.collection.objects.link(camera)
    camera.rotation_euler = Euler((math.radians(62), 0, math.radians(40)))
    lo, hi = _bounds(meshes)
    corners = [Vector((x, y, z)) for x in (lo.x, hi.x) for y in (lo.y, hi.y) for z in (lo.z, hi.z)]
    location, _ = camera.camera_fit_coords(bpy.context.evaluated_depsgraph_get(),
                                           [c for corner in corners for c in corner])
    center = (lo + hi) / 2
    camera.location = center + (location - center) * MARGIN     # the fit is edge to edge
    scene.camera = camera
    scene.render.engine = "BLENDER_WORKBENCH"
    scene.render.resolution_x = scene.render.resolution_y = PREVIEW_SIZE
    scene.render.resolution_percentage = 100
    scene.render.film_transparent = True
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.render.filepath = png_path
    bpy.ops.render.render(write_still=True)
    print(f"HUB preview: {png_path}")


def _bounds(meshes):
    points = [obj.matrix_world @ Vector(corner) for obj in meshes for corner in obj.bound_box]
    if not points:
        return Vector((0, 0, 0)), Vector((0, 0, 0))
    lo = Vector((min(p.x for p in points), min(p.y for p in points), min(p.z for p in points)))
    hi = Vector((max(p.x for p in points), max(p.y for p in points), max(p.z for p in points)))
    return lo, hi


try:
    main()
except SystemExit:
    raise
except Exception as exc:        # make any failure a non-zero exit for the hub
    print(f"HUB error: {exc}", file=sys.stderr)
    sys.exit(1)
