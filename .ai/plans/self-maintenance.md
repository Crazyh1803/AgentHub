# Plan: the hub fixes itself (Hub Maintenance + Fix and retry)

**Asked by Dan, 2026-12-11.** "The hub should be able to address its own
issues, like when that APK wouldn't compile because of one line: instead of
failing, it should resolve the issue itself. This is also where I come to add
new features."

Still five concepts: everything below is a Project, Tasks and Runs.

## Two pieces

**A. Fix and retry (in any project).** When a hub tool run fails (Android
build, Windows build, OpenSCAD, ...), the hub doesn't just stop. It gives the
failure to an agent as a follow-up of that run: the tool, its parameters and
the tail of the log (last ~150 lines, signing secrets already scrubbed). The
agent edits the project (e.g. the one `build.gradle` line). Then the hub runs
the same tool again with the same parameters. At most `max_fix_attempts`
(default 2) per failure, then it stops and shows all attempts in one thread.
The agent never runs the build itself (acceptEdits; agents never get the
keystore passwords): the hub reruns it, as today.

**B. Hub Maintenance (a standing project for the hub's own code).** A
standing type `hub` (like Ideas and Sketchbook): created at startup, pinned,
never deleted. Its folder is a **git worktree of the hub repo** on its own
branch, never the running copy, so an agent can never break the hub you are
using. You come here to report a bug or ask for a feature; it's an ordinary
project page (task form, Make a plan, runs, Git panel).
- Every run there ends with the hub running the hub's tests in that worktree
  (`pytest -q`) and recording the result on the run.
- Changes land on a branch `hub/<slug>`. **Merge into the hub** is a button
  that asks first, needs tests passing, merges into the hub's base branch and
  offers **Restart hub**. Nothing ever merges or restarts on its own.
- **Link from A:** a failure that is the hub's fault, not the project's
  (exit 125 "Hub error", or a Python traceback in `app/`), isn't sent to the
  project's agent. The run page offers **Report to Hub Maintenance**, which
  files a task there with the run's log, prefilled.

## Steps (each: tests, show the diff, stop for review)

- **M1. Fix and retry, by hand.** Failed tool run page gets **Fix and retry**:
  agent follow-up with the log tail, then the same tool rerun, one thread.
  `app/fixretry.py` (deletable) + route + button. Tests: brief contents, rerun
  uses same params, attempt counting stops at the cap.
- **M2. Fix and retry, automatic.** `config/settings.yaml`:
  `fix_and_retry: {auto: true, max_attempts: 2}`. A failed tool run (not a
  usage limit, not a hub error, not cancelled) starts M1 by itself. Plans:
  a failed tool step tries this before the plan goes to `attention`.
- **M3. Hub Maintenance project.** `types/hub.yaml` (standing), hub-side
  worktree setup in `ensure_standing()`, conventions that point agents at
  `CLAUDE.md` / `ARCHITECTURE.md`. Hub files (`project.yaml`, `runs/`,
  `notes/`) stay out of the hub's git history (open question 3).
- **M4. Tests after each run, Merge into the hub, Restart hub.**
  **M4a done (2026-12-13): the hub's tests run on a button only** (Dan's
  call after review: they run agent-written code with Dan's permissions,
  so never before Dan has read the changes).
  **M4b done (2026-12-13): Merge into the hub** merges hub/maintenance's
  tip only after Dan confirms, only if its tests passed and the running
  branch has nothing it lacks (Bring in <branch> first).
  **M4c done (2026-12-13): Restart hub**, offered once the branch has moved
  past the running code; a helper starts the hub again after it stops.
- **M5. Report to Hub Maintenance** from a run that failed on the hub's side.
  **M5 done (2026-12-13):** the link opens Hub Maintenance's task form
  written from the run (secrets hidden); Dan sends it. Hub-side failures
  never go to the project's agent through Fix and retry.
- ARCHITECTURE.md updated in each step that changes structure.

## Open questions

1. Automatic fix (M2) spends tokens without a click. Default `auto: true`
   with 2 attempts, or a button only?
   **Decided (Dan, 2026-12-13): automatic by default, with the button as
   well.** `auto: true`, `max_attempts: 2`.
2. Merging into the running hub: always ask (planned), never automatic?
   **Decided as built (M4b-M4c, merged in #20, 2026-12-13): always asks.**
   Merge into the hub and Restart hub each need Dan's click and confirm;
   the hub's tests too (M4a, button only). Nothing merges or restarts on
   its own.
3. The worktree shares the hub's `.gitignore`. Proposed: the hub-only files
   live in the worktree but are ignored through the worktree's own exclude
   (`git config extensions.worktreeConfig` + per-worktree `info/exclude`), so
   a merge brings only code. Check in M3 that the run snapshot commit still
   works when the brief file is ignored.
   **Done in M3 (2026-12-13) as proposed** (`core.excludesFile` per worktree,
   since `info/exclude` is shared by all worktrees). The snapshot commit
   didn't work with nothing staged: runs now commit only when something is.
