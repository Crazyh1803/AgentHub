# Blender, headless

`blender` (Blender 5.2) is on your PATH. Never open its window: write a
Python (`bpy`) script in this folder and run it headless:

    blender --background --factory-startup --python make.py -- <your args>

Arguments after `--` are in `sys.argv[sys.argv.index("--") + 1:]`. Print
what you need to know (sizes, triangle counts, errors) from the script;
`--factory-startup` starts from the default scene, so delete its cube,
camera and light first if you don't want them in your export.

Useful calls:
- Import: `bpy.ops.import_scene.gltf(filepath="in/raw.glb")`
- Export: `bpy.ops.export_scene.gltf(filepath="out/x.glb", export_format="GLB",
  use_selection=True)` (select only the objects to export first;
  `export_animations=True` keeps actions).
- Units: Blender works in metres; 1 mm = 0.001. GLB is converted to Y-up on
  export and back to Z-up on import automatically.
- `bmesh` for modelling and checks (`bm.calc_volume()`, `e.is_manifold`),
  modifiers (`BOOLEAN`, `BEVEL`, `SOLIDIFY`, `DECIMATE`, `REMESH`) applied with
  `bpy.ops.object.modifier_apply`.
- A quick look: render a PNG with the `BLENDER_WORKBENCH` engine and a camera,
  then read the PNG to see it.

For raw image-to-3D meshes the hub already has a cleanup script you may use
(`MESH_FINISH` below is its full path): it voxel-remeshes, reduces to a
triangle budget, UV-unwraps and bakes the vertex colours into a texture:

    blender --background --factory-startup --python MESH_FINISH -- in.glb out.glb preview.png <tris> <texture px> <voxels>

(defaults the hub uses: tris 5000, texture 1024, voxels 200). It makes no
LODs or collision hulls.
