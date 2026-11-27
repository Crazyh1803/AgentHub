"""Runs inside Blender (v0.4 step 6): app/tools/mesh_finish.py starts it with

    blender --background --factory-startup --python mesh_finish.py --
        <in.glb> <out.glb> <preview.png> <triangles> <texture size> <voxels>

Turns a raw image-to-3D mesh (millions of triangles, often in many loose
pieces, colours stored per vertex) into a game model: a copy is voxel-
remeshed and decimated to the triangle budget, UV-unwrapped, and the raw
mesh's vertex colours are baked onto it as one texture (Cycles, selected to
active, as emission so no lighting is baked in). A mesh with no colours is
only reduced. Then GLB export and a preview render. Result lines start with
"HUB "; any failure exits non-zero.
"""

import math
import os
import sys

import bpy
from mathutils import Vector


def main() -> None:
    args = sys.argv[sys.argv.index("--") + 1:]
    source, glb_out, png_out = (os.path.abspath(a) for a in args[:3])
    tris, tex, voxels = int(args[3]), int(args[4]), int(args[5])
    bpy.ops.wm.read_factory_settings(use_empty=True)
    bpy.ops.import_scene.gltf(filepath=source)
    meshes = [obj for obj in bpy.context.scene.objects if obj.type == "MESH"]
    if not meshes:
        raise SystemExit(f"No mesh in {source}")
    high = _join(meshes)
    size = max(_size(high))
    print(f"HUB raw: {_triangles(high)} triangles, {len(high.data.vertices)} vertices")
    has_colours = bool(high.data.color_attributes)

    low = high.copy()
    low.data = high.data.copy()
    low.name = os.path.splitext(os.path.basename(glb_out))[0]
    bpy.context.scene.collection.objects.link(low)
    _apply(low, "REMESH", mode="VOXEL", voxel_size=size / voxels)
    remeshed = _triangles(low)
    _apply(low, "DECIMATE", ratio=min(1.0, tris / max(remeshed, 1)))
    for attribute in list(low.data.color_attributes):
        low.data.color_attributes.remove(attribute)
    _only(low)
    bpy.ops.object.shade_smooth_by_angle(angle=math.radians(35))
    print(f"HUB reduced: {remeshed} after remesh, {_triangles(low)} triangles now (budget {tris})")

    if has_colours:
        _bake(high, low, tex, size)
        print(f"HUB texture: {tex} x {tex}, baked from the raw mesh's colours")
    else:
        low.data.materials.clear()
        print("HUB texture: none (the raw mesh has no colours)")
    bpy.data.objects.remove(high)
    _only(low)
    os.makedirs(os.path.dirname(glb_out), exist_ok=True)
    bpy.ops.export_scene.gltf(filepath=glb_out, export_format="GLB", use_selection=True)
    print(f"HUB glb: {glb_out} ({os.path.getsize(glb_out) // 1024} KB)")
    _preview(low, png_out)
    print(f"HUB preview: {png_out}")


def _bake(high, low, tex: int, size: float) -> None:
    _only(low)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.uv.smart_project(angle_limit=math.radians(66), island_margin=0.01)
    bpy.ops.object.mode_set(mode="OBJECT")

    source = bpy.data.materials.new("hub_source")
    nodes = source.node_tree.nodes
    nodes.clear()
    colour = nodes.new("ShaderNodeVertexColor")
    colour.layer_name = high.data.color_attributes[0].name
    emission = nodes.new("ShaderNodeEmission")
    output = nodes.new("ShaderNodeOutputMaterial")
    source.node_tree.links.new(colour.outputs["Color"], emission.inputs["Color"])
    source.node_tree.links.new(emission.outputs["Emission"], output.inputs["Surface"])
    high.data.materials.clear()
    high.data.materials.append(source)

    image = bpy.data.images.new(low.name + "_basecolor", tex, tex)
    material = bpy.data.materials.new(low.name)
    texture = material.node_tree.nodes.new("ShaderNodeTexImage")
    texture.image = image
    material.node_tree.nodes.active = texture
    bsdf = material.node_tree.nodes["Principled BSDF"]
    bsdf.inputs["Roughness"].default_value = 0.8
    material.node_tree.links.new(texture.outputs["Color"], bsdf.inputs["Base Color"])
    low.data.materials.clear()
    low.data.materials.append(material)

    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.samples = 1
    _use_gpu(scene)
    bpy.ops.object.select_all(action="DESELECT")
    high.select_set(True)
    low.select_set(True)
    bpy.context.view_layer.objects.active = low
    bpy.ops.object.bake(type="EMIT", use_selected_to_active=True,
                        cage_extrusion=size * 0.01, max_ray_distance=size * 0.03, margin=8)
    image.pack()        # so the GLB export embeds it


def _use_gpu(scene) -> None:
    """Cycles on the GPU when there is one; the CPU works too, slower."""
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        for kind in ("OPTIX", "CUDA", "HIP", "METAL", "ONEAPI"):
            try:
                prefs.compute_device_type = kind
            except TypeError:
                continue
            prefs.get_devices()
            if any(d.type != "CPU" for d in prefs.devices):
                for device in prefs.devices:
                    device.use = True
                scene.cycles.device = "GPU"
                return
    except Exception:       # noqa: BLE001 - any trouble here means the CPU
        pass


def _preview(obj, png_out: str) -> None:
    scene = bpy.context.scene
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x = scene.render.resolution_y = 512
    scene.render.film_transparent = True
    scene.world = scene.world or bpy.data.worlds.new("hub_world")
    scene.world.color = (0.6, 0.6, 0.6)
    sun = bpy.data.objects.new("hub_sun", bpy.data.lights.new("hub_sun", "SUN"))
    sun.data.energy = 3
    sun.rotation_euler = (math.radians(50), 0, math.radians(30))
    scene.collection.objects.link(sun)
    lo, hi = _bounds(obj)
    center, radius = (lo + hi) / 2, (hi - lo).length / 2
    camera = bpy.data.objects.new("hub_camera", bpy.data.cameras.new("hub_camera"))
    scene.collection.objects.link(camera)
    scene.camera = camera
    direction = Vector((math.sin(math.radians(-30)), -math.cos(math.radians(-30)), 0.55)).normalized()
    camera.location = center + direction * radius * 3.2
    camera.rotation_euler = (center - camera.location).to_track_quat("-Z", "Y").to_euler()
    os.makedirs(os.path.dirname(png_out), exist_ok=True)
    scene.render.filepath = png_out
    bpy.ops.render.render(write_still=True)


def _join(meshes):
    _only(meshes[0])
    for obj in meshes[1:]:
        obj.select_set(True)
    if len(meshes) > 1:
        bpy.ops.object.join()
    return bpy.context.view_layer.objects.active


def _only(obj) -> None:
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj


def _apply(obj, kind: str, **props) -> None:
    _only(obj)
    modifier = obj.modifiers.new(kind.lower(), kind)
    for key, value in props.items():
        setattr(modifier, key, value)
    bpy.ops.object.modifier_apply(modifier=modifier.name)


def _triangles(obj) -> int:
    return sum(len(p.vertices) - 2 for p in obj.data.polygons)


def _bounds(obj):
    points = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    lo = Vector((min(p.x for p in points), min(p.y for p in points), min(p.z for p in points)))
    hi = Vector((max(p.x for p in points), max(p.y for p in points), max(p.z for p in points)))
    return lo, hi


def _size(obj):
    lo, hi = _bounds(obj)
    return hi - lo


try:
    main()
except SystemExit:
    raise
except Exception as exc:        # make any failure a non-zero exit for the hub
    print(f"HUB error: {exc}", file=sys.stderr)
    sys.exit(1)
