"""Runs inside Blender (v0.4 step 6): app/tools/sprites.py starts it with

    blender --background --factory-startup [<file.blend>] --python sprites.py --
        <file.glb or -> <out folder> <stem> <directions> <size> <elevation>

Renders the model from <directions> evenly spaced angles around it (0 is
the front, -Y), with one orthographic camera fitted to the whole model so
every frame has the same scale, on a transparent background: sprites for a
2D game. Files: <out folder>/<stem>_<degrees>.png. Result lines start with
"HUB "; any failure exits non-zero.
"""

import math
import os
import sys

import bpy
from mathutils import Vector


def main() -> None:
    args = sys.argv[sys.argv.index("--") + 1:]
    source, out, stem = args[0], os.path.abspath(args[1]), args[2]
    directions, size, elevation = int(args[3]), int(args[4]), float(args[5])
    if source != "-":
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.import_scene.gltf(filepath=os.path.abspath(source))
    meshes = [obj for obj in bpy.context.scene.objects if obj.type == "MESH" and obj.visible_get()]
    if not meshes:
        raise SystemExit("No visible meshes to render")
    points = [obj.matrix_world @ Vector(c) for obj in meshes for c in obj.bound_box]
    lo = Vector((min(p.x for p in points), min(p.y for p in points), min(p.z for p in points)))
    hi = Vector((max(p.x for p in points), max(p.y for p in points), max(p.z for p in points)))
    center, radius = (lo + hi) / 2, max((hi - lo).length / 2, 1e-3)

    scene = bpy.context.scene
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x = scene.render.resolution_y = size
    scene.render.film_transparent = True
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGBA"
    scene.world = scene.world or bpy.data.worlds.new("hub_world")
    scene.world.color = (0.6, 0.6, 0.6)
    sun = bpy.data.objects.new("hub_sun", bpy.data.lights.new("hub_sun", "SUN"))
    sun.data.energy = 3
    sun.rotation_euler = (math.radians(50), 0, math.radians(30))
    scene.collection.objects.link(sun)
    camera = bpy.data.objects.new("hub_sprites", bpy.data.cameras.new("hub_sprites"))
    camera.data.type = "ORTHO"
    camera.data.ortho_scale = radius * 2.1
    scene.collection.objects.link(camera)
    scene.camera = camera
    os.makedirs(out, exist_ok=True)
    tilt = math.radians(elevation)
    for index in range(directions):
        degrees = round(360 * index / directions)
        yaw = math.radians(degrees)
        direction = Vector((math.sin(yaw) * math.cos(tilt), -math.cos(yaw) * math.cos(tilt), math.sin(tilt)))
        camera.location = center + direction * radius * 4
        camera.rotation_euler = (center - camera.location).to_track_quat("-Z", "Y").to_euler()
        scene.render.filepath = os.path.join(out, f"{stem}_{degrees:03d}.png")
        bpy.ops.render.render(write_still=True)
    print(f"HUB sprites: {directions} x {size}px in {out}")


try:
    main()
except SystemExit:
    raise
except Exception as exc:        # make any failure a non-zero exit for the hub
    print(f"HUB error: {exc}", file=sys.stderr)
    sys.exit(1)
