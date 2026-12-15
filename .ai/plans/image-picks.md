# Image picks: choose one picture, check image steps, start from your art

Dan, 2026-12-15, after Gagaball plan 702: the hub made several pictures
but he could not say which one he liked; the sprite-sheet steps never
stopped for his check; and ComfyUI drew "Racer Rex" as a yellow T-rex,
because z-image-turbo reads only text and never saw his art.

He chose all four fixes, built in small steps with a review stop after each.
No new concept: a pick is part of a step's check (CK1-CK5).

## IP1: keep check notes
`recheck()` keeps "checked: looks good (run #N)" on any step that was
checked (it has `tries`), not only on agent steps. Today approving a draft
after a check wipes a tool step's note. Test in test_plans.py.

## IP2: pick one picture at a check
- When a checking step made two or more pictures, each picture in its
  output gets a **Use this one** button. The button answers the check like
  Looks good, and also records `picked: <path>` on the step. Its note
  reads "checked: picked <file> (run #N)".
- Plain Looks good still means "any of them".
- Later agent steps that come after it are told: "Dan picked <file> from
  step N; use that one, not the others."
- Phone: the check message numbers its pictures, and "1", "2" or "3" picks
  one. The buttons stay Looks good and Leave it.
- Tests: answer_check with a pick, the route, the brief line, and the
  phone reply.

## IP3: image steps stop for a check by default
- When a plan is made, the hub marks a ComfyUI, Blender or sprites step
  for a check if a later step depends on it. Dan can still untick it.
  This happens only when the plan is made, so an untick survives edits.
- The planner brief says why: "pictures and models that later steps build
  on always stop for the owner's check".
- Tests in test_planner.py / test_plans.py.

## IP4: start from a picture (ComfyUI image-to-image)
- The ComfyUI tool gets an `image=` parameter: a picture in the project.
  The tool uploads it to ComfyUI (`/upload/image`) and puts it into the
  workflow's LoadImage node. It also takes a `strength=` setting from 0
  to 1 (how far the result may move from the picture).
- `image=step:N` means the picture Dan picked at step N's check. If step
  N made a single picture, it means that one. It is resolved when the
  step runs.
- New workflow `z-image-turbo-img2img` in agent-kit's workflows folder
  (LoadImage -> scale -> VAEEncode -> KSampler with denoise =
  strength). It is built on the existing z-image-turbo graph.
- Planner brief: when an image must match an existing character or
  picture, use `image=` with that file, or with `step:N` of the concept
  step.
- Tests use a fake ComfyUI, like the existing ones. Then one real run on
  Racer Rex's concept picture, which Dan looks at.

- Dan added on 2026-12-15: the Wan 2.2 video workflow takes a picture
  too. New `wan22-i2v` workflow in `config/workflows`: the wan22-ti2v
  graph with a LoadImage feeding `Wan22ImageToVideoLatent`'s
  `start_image`, so the video starts from that picture (Racer Rex
  walking, not a new character). It uses the same `image=` parameter;
  `strength=` does not apply to video.
