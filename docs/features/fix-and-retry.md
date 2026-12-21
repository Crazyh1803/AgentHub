# Fix and retry

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added, M1, Dan 2026-12-11)

`.ai/plans/self-maintenance.md`. A failed hub tool run (a build, a model) can
go to an agent and then run again, instead of just failing. Still five
concepts: a Fix and a Retry are ordinary tasks and runs in the same thread.

- **Rules:** `app/fixretry.py` (deletable with its route and button): titles
  (`Fix: <title>`, `Retry: <title>`, never piled up), the agent's request (the
  tool, its parameters and the last 150 lines of output and of stderr; don't
  run the tool yourself; if the cause is outside the project, change nothing
  and say so), the attempt count and `why_not()`.
- **Button:** the run page of a finished tool run with a non-zero exit shows
  **Fix and retry** (`POST /runs/<id>/fix`, `fix_run()` in `engine.py`), unless
  the run already has a follow-up. Refused, with the reason shown instead: a
  hub error (exit 125: the hub's fault, not the project's), or
  `MAX_ATTEMPTS` (2) fixes already in this run's chain (counted back through
  Fix/Retry runs to the first plain run, by title), or a run whose brief file
  (its parameters) is gone. The route refuses whatever the page wouldn't offer:
  a run that worked, is still going, or was an agent's.
- **Fix:** an agent task (`code`, routed `auto`) following the failed run,
  with `no_ask` so it never stops to ask first. It runs through `_Then`, an
  `add_task()` wrapper that calls back with the run id when the job ends.
- **Retry:** if the fix exited 0 and changed files (`should_retry()`), the
  same tool runs with the failed run's parameters (its brief file), following
  the fix, on the same background thread (`_Now`). Otherwise the thread stops
  at the fix, whose output says why. If the retry can't start (the project
  busy, the tool gone), `runs.add_note()` puts the reason in the fix run's
  stderr, on its page. A tool removed meanwhile (a recipe) is not rerun, never
  routed to an agent instead.
- **Signed builds** (`signs()`: `android_build kind=aab`, read with the tools'
  own `parse_params()`; unreadable parameters count as signing) are fixed but never
  rerun by the hub: the retry would run agent-changed Gradle code with the
  keystore passwords loaded. The request tells the agent Dan checks the change
  and runs it again.
- **Automatic** *(M2, Dan 2026-12-13)*: `fix_and_retry: {auto, max_attempts}`
  in `config/settings.yaml`, read at each use by `fixretry.load_config()`
  (default on, 2 fixes; `max_attempts` also caps the button, and is never
  above `MOST_ATTEMPTS` (5), since `_chain()` reads 12 runs, 6 fixes). When a tool
  run's job ends in `_run_and_rescan()`, `_auto_fix()` starts `fix_run()` on
  its own thread (`_Threads`) unless `auto_why_not()` says no: auto off, a
  usage-limit reply, or anything `why_not()` refuses. A failed retry comes
  back the same way, so the cap ends the chain; the last retry then gets a
  note "stopped after N fixes". A fix that can't start (no agent, the
  project busy) leaves a note on the failed run. Runs of an active plan are
  skipped here: the plan fixes its own steps.
- **Plans** *(M2)*: `plans.finish()` takes `fix(failed run id)`. A failed
  step run (not an install phase, plan still running) goes to
  `_fix_plan_step()`, which runs Fix then Retry right away on the plan's
  thread with `_start_task(plan_owned=True)` (the plan holds the project, so
  its busy state doesn't count), up to the cap. If a retry works, the step is
  `done` with that run and the note "failed, then fixed and run again";
  otherwise it fails and the plan goes to `attention` as before. The plan's
  `still_running()` is checked before each fix and retry, so Stop during a
  fix starts nothing more. The agents that made fixes go in the step's
  `fixed_by`: they count as having worked on the plan (`_plan_agents()`)
  and as authors for a review step after it, so no review goes to them.
- **Exact replay:** a retry's form has `exact_params`, so `_plan_tool()`
  adds no quality parameters: it runs exactly the failed run's saved
  parameters, the same ones `signs()` checked (both paths).
- **Quiet in a plan:** in a whole plan the fix and the retry get `quiet`
  (`_run_and_rescan(announce=False)`): the plan announces itself once.
  A step run alone announces as before. A draft edit (`recheck()`) keeps a
  step's `fixed_by`.
- Not yet: pipelines (`pipeline.finish()`, stops at the first failure)
  don't fix a failed step.
