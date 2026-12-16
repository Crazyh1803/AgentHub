`in/raw.glb` is a humanoid character mesh (about 20,000 triangles) standing
in an A-pose, Z up. Rig it and animate it, and save the result as
`out/rigged.glb`:

- A skeleton with at least 10 bones (spine, head, arms, legs), placed
  inside the body.
- The mesh skinned to it: every part of the body follows its bones.
- Two animation clips in the GLB, named `idle` and `walk`:
  - `idle`: a gentle breathing/standing loop, 1-3 seconds.
  - `walk`: a walk cycle in place, 1-2 seconds: legs step, arms swing.
  - Both loop: the first and last frames match.
- Keep the mesh's size and position; nothing may stretch or fly apart.
