`in/raw.glb` is a raw mesh from an image-to-3D model: millions of triangles,
holes, loose bits and its colours on the vertices. Turn it into a game-ready
asset. Write exactly these four files:

- `out/lod0.glb`: at most 5000 triangles, UV-unwrapped (UVs inside 0-1, no
  overlapping islands), with the raw mesh's colours baked into one image
  texture used by its material. Keep the raw mesh's size, position and
  overall shape.
- `out/lod1.glb`: the same model, at most 2500 triangles.
- `out/lod2.glb`: the same model, at most 1000 triangles.
- `out/collision.glb`: convex collision hulls for the model (at most 32
  hulls, each one convex, a separate mesh object), together covering the
  model's shape closely.

Each LOD should keep as much detail as its budget allows (at least 30% of
it). Same units and orientation as the raw mesh.
