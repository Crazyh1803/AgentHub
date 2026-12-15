# Step checks: stop after a step, look, approve or redo 

Asked by Dan 2026-12-15: "check a step, ask it to change what it did and then
resume the plan", e.g. look at the first draft before animating it.

Still five concepts: a check is a flag on a plan step; each try is an ordinary
task and run in the step's thread.

## How it works
- A step gets `check: true` ("Stop for my check"): a box in the step's
  details in a draft, kept through `raw_steps()` and Save like `agent`.
- When a checked step's run ends OK (after any automatic Fix and retry), the
  step goes to the new status `checking`, not `done`. It counts as not
  finished, so only the steps waiting for it hold; the rest keep running
  (Dan, 2026-12-15). The plan goes to the new status `checking` once nothing
  else can run.
- The row opens with **Show** already open (what the step made, L6) and two
  actions:
  - **Looks good**: the step becomes `done` and the plan carries on.
  - **Change it**: a text box ("what to change"). The step runs again as a
    follow-up of its last run (`follows_run_id`), so an agent sees what it
    did plus Dan's notes; a Qwen step gets the notes added to its brief; a
    tool step (ComfyUI and others) shows its `name=value` input to edit
    (prompt, seed...) instead, since a tool can't read notes. Then it stops
    for a check again.
  - Skip and Stop work as they do now.
- The step keeps `tries` (its run ids) so the row can list earlier drafts.
- Stop for a check counts as "the plan needs you" in the workbench and the
  project's state, like `attention`.

## Build steps (each: tests, show, stop for review)
- CK1 `app/plans.py`: `check`, the `checking` statuses, `finish()` pauses,
  `approve_step()` / `redo_step(notes | params)`, under the plan lock. Tests.
- CK2 `app/main.py`: routes `.../steps/<n>/ok` and `.../steps/<n>/redo`
  (htmx only, fingerprint like PA6); `_prepare_step()` builds the redo
  (follow-up, notes, or the edited params). Tests.
- CK3 plan page: the checkbox, the checking row (Show open, Looks good,
  Change it), earlier tries. Browser check.
- CK4 planner: the brief says a step may carry `"check": true` when later
  steps build on what it makes (Dan, 2026-12-15: the planner suggests, Dan
  can tick or untick any step before Approve).
- CK5 phone (Dan, 2026-12-15: in this build): `notify` kind `check_waiting` with the step's pictures;
  reply "ok" or "change: <notes>".
- ARCHITECTURE.md updated in each step that changes structure.

## Delegation
- CK1 tests: `ak-delegate codex` (independent author). Rest by the lead.
- Every step: `ak-review`.
