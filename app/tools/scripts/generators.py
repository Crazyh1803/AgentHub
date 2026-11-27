"""Runs inside Blender (v0.4 step 6, option a): app/tools/blender_make.py
starts it with

    blender --background --factory-startup --python generators.py --
        <kind> <out.glb> <preview.png> <seed> <size> <height>

Quick low-poly models for filler and prototypes, no agent and no tokens:
crate, rock, tree, terrain. Plain colours, no textures. The same seed gives
the same model. Result lines start with "HUB "; any failure exits non-zero.
"""

import math
import os
import random
import sys

import bpy
from mathutils import Vector, noise


def main() -> None:
    args = sys.argv[sys.argv.index("--") + 1:]
    kind, glb_out, png_out = args[0], os.path.abspath(args[1]), os.path.abspath(args[2])
    seed, size, height = int(args[3]), float(args[4]), float(args[5])
    bpy.ops.wm.read_factory_settings(use_empty=True)
    random.seed(seed)
    GENERATORS[kind](size, height, seed)
    meshes = [obj for obj in bpy.context.scene.objects if obj.type == "MESH"]
    triangles = sum(len(p.vertices) - 2 for obj in meshes for p in obj.data.polygons)
    print(f"HUB {kind}: {len(meshes)} parts, {triangles} triangles, seed {seed}")
    os.makedirs(os.path.dirname(glb_out), exist_ok=True)
    bpy.ops.export_scene.gltf(filepath=glb_out, export_format="GLB", export_apply=True)
    print(f"HUB glb: {glb_out}")
    _preview(meshes, png_out)
    print(f"HUB preview: {png_out}")


def crate(size: float, height: float, seed: int) -> None:
    """A box with darker beams along its edges."""
    s = size / 2
    _box("body", (0, 0, s), (s * 0.94, s * 0.94, s * 0.94), _material("wood", (0.55, 0.36, 0.2)))
    beam = _material("beam", (0.33, 0.2, 0.1))
    t = size * 0.08
    for x in (-1, 1):
        for y in (-1, 1):
            _box("post", (x * (s - t), y * (s - t), s), (t, t, s), beam)
    for z in (t, size - t):
        for x in (-1, 1):
            _box("rail", (x * (s - t), 0, z), (t, s, t), beam)
        for y in (-1, 1):
            _box("rail", (0, y * (s - t), z), (s, t, t), beam)


def rock(size: float, height: float, seed: int) -> None:
    """A lumpy, flat-shaded stone."""
    bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=2, radius=size / 2)
    obj = bpy.context.active_object
    offset = Vector((seed * 1.7, seed * 0.3, seed * 2.1))
    for vertex in obj.data.vertices:
        bump = 1 + 0.35 * noise.noise(vertex.co * 1.8 / size + offset)
        vertex.co *= bump
    obj.scale.z = random.uniform(0.55, 0.8)
    obj.location.z = size * obj.scale.z * 0.4
    _set_material(obj, _material("stone", (0.42, 0.42, 0.4)))


def tree(size: float, height: float, seed: int) -> None:
    """A trunk and stacked cones of leaves."""
    trunk_h = size * 0.35
    bpy.ops.mesh.primitive_cylinder_add(vertices=8, radius=size * 0.07, depth=trunk_h,
                                        location=(0, 0, trunk_h / 2))
    _set_material(bpy.context.active_object, _material("bark", (0.35, 0.22, 0.12)))
    leaves = _material("leaves", (0.2, 0.5, 0.2))
    layers = 3
    for i in range(layers):
        radius = size * (0.42 - i * 0.09) * random.uniform(0.9, 1.1)
        z = trunk_h + i * size * 0.2
        bpy.ops.mesh.primitive_cone_add(vertices=8, radius1=radius, depth=size * 0.35,
                                        location=(0, 0, z + size * 0.17))
        cone = bpy.context.active_object
        cone.rotation_euler.z = random.uniform(0, math.pi)
        _set_material(cone, leaves)


def terrain(size: float, height: float, seed: int) -> None:
    """A square of rolling ground."""
    bpy.ops.mesh.primitive_grid_add(x_subdivisions=48, y_subdivisions=48, size=size)
    obj = bpy.context.active_object
    offset = Vector((seed * 3.1, seed * 1.3, 0))
    for vertex in obj.data.vertices:
        point = vertex.co * (3 / size) + offset
        vertex.co.z = height * (noise.noise(point) + 0.5 * noise.noise(point * 2.3))
    _set_material(obj, _material("ground", (0.3, 0.45, 0.2)))


GENERATORS = {"crate": crate, "rock": rock, "tree": tree, "terrain": terrain}


def _box(name, location, half, material) -> None:
    bpy.ops.mesh.primitive_cube_add(location=location)
    obj = bpy.context.active_object
    obj.name = name
    obj.scale = half
    bpy.ops.object.transform_apply(scale=True)
    _set_material(obj, material)


def _material(name, rgb):
    material = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    material.diffuse_color = (*rgb, 1)
    bsdf = material.node_tree.nodes.get("Principled BSDF") if material.node_tree else None
    if bsdf:
        bsdf.inputs["Base Color"].default_value = (*rgb, 1)
        bsdf.inputs["Roughness"].default_value = 0.9
    return material


def _set_material(obj, material) -> None:
    obj.data.materials.clear()
    obj.data.materials.append(material)
    for polygon in obj.data.polygons:
        polygon.use_smooth = False


def _preview(meshes, png_out: str) -> None:
    scene = bpy.context.scene
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x = scene.render.resolution_y = 512
    scene.render.film_transparent = True
    scene.world = bpy.data.worlds.new("hub_world")
    scene.world.color = (0.6, 0.6, 0.6)
    sun = bpy.data.objects.new("hub_sun", bpy.data.lights.new("hub_sun", "SUN"))
    sun.data.energy = 3
    sun.rotation_euler = (math.radians(50), 0, math.radians(30))
    scene.collection.objects.link(sun)
    points = [obj.matrix_world @ Vector(c) for obj in meshes for c in obj.bound_box]
    lo = Vector((min(p.x for p in points), min(p.y for p in points), min(p.z for p in points)))
    hi = Vector((max(p.x for p in points), max(p.y for p in points), max(p.z for p in points)))
    center, radius = (lo + hi) / 2, max((hi - lo).length / 2, 1e-3)
    camera = bpy.data.objects.new("hub_camera", bpy.data.cameras.new("hub_camera"))
    scene.collection.objects.link(camera)
    scene.camera = camera
    direction = Vector((math.sin(math.radians(-30)), -math.cos(math.radians(-30)), 0.55)).normalized()
    camera.location = center + direction * radius * 3.2
    camera.rotation_euler = (center - camera.location).to_track_quat("-Z", "Y").to_euler()
    os.makedirs(os.path.dirname(png_out), exist_ok=True)
    scene.render.filepath = png_out
    bpy.ops.render.render(write_still=True)


try:
    main()
except SystemExit:
    raise
except Exception as exc:        # make any failure a non-zero exit for the hub
    print(f"HUB error: {exc}", file=sys.stderr)
    sys.exit(1)
