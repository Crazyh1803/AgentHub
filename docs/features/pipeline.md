# Pipeline

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added, v0.3 step 5)

`app/pipeline.py`. A project type may list a `pipeline`: tool names in
order, each with a short description (`3d-print`: `openscad`, then
`creality_print`, then `printer`). A project of that type shows a Pipeline
panel (`_pipeline.html`) above the task form, with one parameter box per
step and a Run pipeline button (`POST /projects/<id>/pipeline`).

- **Steps** (`load_steps()`): `ready` (the tool exists and `pick_tool()`
  allows it), `blocked` (it exists but is unavailable or not
  `can_drive: [hub]`; the pipeline will not start), `skipped` (an
  `optional` tool, the printer, that can't run now: the rest still runs)
  or `missing` (no such tool; shown as "not built yet" and skipped).
- **Checks before anything runs:** no blocked step, the project not busy,
  every step's parameters are `name=value` lines, and the first step can
  build its commands now. Later steps work on what earlier ones make (the
  slicer needs the STLs), so their full check happens when they run; bad
  input there is exit code 126 and stops the pipeline.
- **Running:** each ready step is an ordinary tool run: its own task
  (title `<title>: step i of n, <tool>`, type `other`, the step's
  parameters as its description), run, snapshot and run commit, and
  `runs/<id>.md` noting `step i of n of the pipeline`. Each step's task
  follows the run before it (`follows_run_id`), so the run page links
  "Follows" and "Next" (`followed_by()` in `app/runs.py`). `start()` makes
  the first run before the redirect to its page; `finish()` runs the steps
  in a background task, rescans the assets after each, and stops at the
  first non-zero exit code. Still five concepts: a pipeline is not stored,
  only its tasks and runs are.
- **Busy:** from `start()` until `finish()` returns (even if a step
  crashes) the project is in `pipeline._active`. Sending a task, starting
  another pipeline or deleting the project is refused meanwhile, and the
  hub does not close with the browser. A run page keeps polling while its
  pipeline runs, so the "Next" link appears without a reload.
