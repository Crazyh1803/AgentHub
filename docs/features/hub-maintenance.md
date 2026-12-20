# Hub Maintenance

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added, M3, Dan 2026-12-11)

`.ai/plans/self-maintenance.md`. A standing project (`types/hub.yaml`,
type `hub`, label "Hub Maintenance") for the hub's own code: the place to
report a bug or ask for a feature. Still five concepts: an ordinary project.

- **Folder:** a git worktree of the hub's repo (`hub_project.HUB_ROOT`, the
  checkout the hub runs from) at `<projects_root>/Hub Maintenance`, on
  branch `hub/maintenance` (made from the hub's HEAD the first time, reused
  after). Never the running copy: an agent there can't break the hub in use.
- **Created at startup:** `ensure_standing(..., prepare)` calls
  `main._prepare_standing()` before adding a standing project; for `hub` it
  runs `hub_project.prepare()`: make the worktree (or check an existing
  folder is a linked worktree of the hub's repo on `hub/maintenance`, never
  the running checkout or another branch, else refuse), then the excludes.
  A write failure there is a problem too, never a crash at startup. A hub that
  isn't a git repo (or sits inside another repo), or a foreign folder of
  that name, is a printed problem
  and the hub starts without the project. The type has `worktree: hub`: called
  without `prepare`, `ensure_standing()` skips it, so it is never made as
  a plain folder.
- **The hub's records stay out of its history:** project.yaml,
  decisions.md, STATE.md, notes/, assets/ and runs/ are excluded in that
  worktree only: `extensions.worktreeConfig` on the repo, and
  `core.excludesFile` (per worktree) pointing at `hub-exclude` in the
  worktree's private git folder. That setting replaces the user's global
  excludes in this worktree, so the rules it would inherit (the repo's own
  `core.excludesFile`, else the global one, else the system's, else git's
  default; an ignored
  `.env`) are copied into `hub-exclude` first, and the hub's rules last, so
  a copied `!` rule can't take them back. The hub's .gitignore and its other
  checkouts are unchanged. So `import_project()` commits only files the
  repo doesn't ignore (`_not_ignored()`; none here), and `execute_run()`
  commits only when something is staged (`runs._commit()`): a run that
  changed no code makes no commit, and one that did commits only code on
  `hub/maintenance`.
- **Forms:** `POST /projects` and `POST /projects/import` refuse a
  standing type (as `promote_idea` and adopt already did): only startup
  makes those.
- **Conventions:** agents read CLAUDE.md, the v0.1 spec and ARCHITECTURE.md
  first and never add the records above to the hub's history.
- **Run the hub's tests** *(M4a, app/hub_tests.py; button only, Dan
  2026-12-13)*: the suite runs agent-written tests with Dan's own
  permissions and environment, so it never starts by itself. A finished
  Hub Maintenance run's page (`hub_run` in `_run_context()`) has the
  button; `POST /runs/{id}/hub-tests` (the page's project uid; Hub
  Maintenance only, folder still on its branch, hub not stopping, no suite
  already running) starts `hub_tests.run_tests(folder, commit, results)`
  on the branch's commit at that moment. It runs `pytest -q` with the
  hub's own Python (python.exe beside pythonw.exe) in a throwaway detached
  worktree of the commit (temp folder `agenthub-tests-*`), so uncommitted
  edits and later runs aren't tested. One suite at a time (a lock held
  until the result is saved); a commit already tested isn't run again.
  60-minute cap, after which pytest's whole process tree is ended
  (`procs.ProcessTree`).
  The result goes to the hub's data folder, `data/hub-tests/<sha>.json`
  (commit, passed, summary, last 60 lines), never the worktree an agent
  can write to, and a note on the run ("Hub tests passed on abc1234:
  ..."). `hub_tests.passed(results, commit)`, which takes only a full sha
  and trusts only a record with a string commit and summary and a boolean
  `passed`, is what Merge into the hub will check. When the hub closes,
  the lifespan calls `hub_tests.stop()`: the running suite's process tree
  is ended, nothing is recorded ("Hub tests stopped: the hub closed") and
  no other starts (`start()` at startup clears that). A suite counts as
  work for keep-awake (`_hub_working()`). Checkouts left by a hub that
  stopped mid-suite anyway are removed at startup (`_check_hub_projects()`
  -> `hub_tests.clean_up()`) and before each suite.
  *Shown while it runs (Dan, 2026-12-14):* `reserve(commit)` remembers
  the commit and the start time until `release()`; `hub_tests.running()`
  returns them. The run page loads `GET /runs/{id}/hub-tests`
  (`_hub_tests_status.html`): "Hub tests running on abc1234 since 07:28",
  reloading itself every 15 s, then the result for hub/maintenance's
  current commit, its failing tests (`hub_tests.failures()`, from pytest's
  short summary) and the next step. The Merge panel shows the same running
  line and the failing tests, and reloads itself while a suite runs. The
  button's reply is that same fragment.
- **Merge into the hub** *(M4b, app/hub_merge.py)*: a panel on Hub
  Maintenance's page (`_hub_merge.html`, loaded from `GET
  /projects/{id}/hub-merge`) shows hub/maintenance's commit, the branch
  the running hub is on (`running_branch()`; a detached hub has nothing to
  merge into), the commits to merge and the commit's test result. Merge is
  offered only when the commit's tests passed (`hub_tests.result_for()`)
  and the running branch has no commit hub/maintenance lacks, so the
  merged tree is exactly the tested one. `POST .../hub-merge` (htmx only,
  `hx-confirm` first) takes the sha, running branch and its tip the page
  showed, and `merge()` checks again: still on that branch at that tip,
  the sha still hub/maintenance's tip, tests passed, nothing behind, no
  merge in progress. It makes the merge commit from the tested commit's
  own tree (`git commit-tree <sha>^{tree} -p <tip> -p <sha>`), then
  `_apply()` moves the checkout and the branch to it only while the
  checkout is still on that branch at that tip: it refuses if a file the
  merge adds already exists (untracked or ignored: `read-tree` would
  overwrite an ignored one), `read-tree -m -u <tip> <merged>` updates the
  files and index (refusing changed or untracked files; git's index lock
  keeps a switch out meanwhile), HEAD must still name the branch, and
  `update-ref <branch> <merged> <tip>` moves it only if it is still at
  the tip. If HEAD or the branch moved, the files go back (`read-tree -m
  -u <merged> <tip>`) and nothing changes; only a switch between the last
  two steps is left, and the check after reports it. A failure reports what
  the branch now holds (`_where()`). It runs under `_admission`, refused
  while anything runs anywhere (`_hub_working()`, which counts the hub's
  tests from the button's click: `hub_tests.reserve()` is taken under
  `_admission` too, and released once the result is noted; any
  `_claimed`), since it changes the hub's own files. The running hub keeps
  its old code until it restarts (M4c). When the running branch moved on,
  **Bring in <branch>** (`POST .../hub-merge/bring-in`, `bring_in()`)
  merges the tip the page showed (refused if the running branch moved
  since) into hub/maintenance in the worktree while that project is
  claimed (`--no-overwrite-ignore`). It is refused while a merge is
  already in progress there, so hand-made resolutions are never thrown
  away; a failed merge is aborted only when MERGE_HEAD is the tip it
  merged (someone else's is left alone), and if aborting fails the notice
  says so. The new commit then needs its own test run. `running_branch()`
  reads the full `refs/heads/...` ref, so a tag named like the branch
  changes nothing.
- **Update the hub, simpler (Dan, 2026-12-14)**: the Merge panel is now
  "Update the hub", in plain words and two steps. *Step 1, Test the
  changes:* the panel has its own button (`POST .../hub-merge/test`, htmx
  only), the same suite as the run page's button, noted on Hub
  Maintenance's latest finished run. *Step 2, Update the hub:* the merge
  above, and when it succeeds the panel posts `/hub/restart` by itself
  (`merged` in the context), so merging and restarting are one press.
  Two things stopped the old flow from ever finishing: every update
  leaves a merge commit on the running branch that hub/maintenance lacks,
  so the next update always asked for Bring in and another 20-minute run.
  Now `hub_merge._adds_nothing()` (`git merge-tree --write-tree`) drops
  the running branch's missing commits when merging them in would change
  none of hub/maintenance's files, and `hub_tests.tested()` accepts a
  result for another commit with exactly the same files (same tree; the
  newest 30 results are compared). The merged tree is still exactly the
  tested one. Messages say "the hub's latest code", "changes" and "tests"
  instead of branch and commit names.
- **Restart hub** *(M4c, app/restart.py)*: the Merge into the hub panel
  offers it when the running hub's code (`instance.code_version()`, read
  at startup) isn't its branch's commit now (`_running_code()`). `POST
  /hub/restart` (htmx only, `hx-confirm` first) takes the "restart"
  claim (`instance.claim()`: no new runs start), is refused while
  anything works (`_hub_working()`, any `_claimed`) and answers beside
  the button (`#restart-status`, so a refusal leaves the button there)
  with `_restarting.html`; `web/restart.js` polls `/hub/instance`, each
  check aborted within the time left, with capped backoff, until another
  process id answers, then reloads. If the same hub answers with
  `stopping: false` (the restart gave up) it says so at once; after 3
  minutes it says where the logs are. A timer then runs
  `_restart_if_idle()`: once idle it starts the helper
  (`restart.start_helper()`: `python -m app.restart <pid> <host> <port>
  <log> -- <command>`, with `CREATE_BREAKAWAY_FROM_JOB` so the desktop
  hub's kill-on-close job doesn't end it; where breakaway is refused there
  is no restart) and waits up to 15 s for it to print READY (it loaded
  the merged code and understood its arguments; its errors go to the
  log). Only then does it stop the hub (`instance.request_quit()`, as
  `/hub/quit`); otherwise the claim is released and the hub runs on. The
  helper waits up to 2 minutes for the old process to end and 30 s for
  its port to be free, otherwise it starts nothing (never two hubs), then
  starts the hub again with its own command line (`restart.command()`:
  `sys.executable` + `sys.orig_argv[1:]`, so `pythonw -m app.desktop` or
  `python -m uvicorn ...`) in the hub's folder, without run-browser.bat's
  one-time `HUB_LAUNCH_ID`. The restarted hub gets explicit handles to
  data/hub-restart.log (never the helper's own, whose reader has gone),
  so a restarted desktop window logs there, not data/hub.log. The helper
  holds the old process (`watch()`: a Windows handle) before it says
  READY: only "no such process" counts as gone, and one it may not watch
  means no READY, so no stop. A helper that starts but stays silent is
  killed before its pipe is closed, so the hub never waits on it.
- **Report to Hub Maintenance** *(M5, app/hub_report.py)*: a finished,
  failed run is the hub's own failure (`is_hub_side()`) when it exited
  125 (Hub error) or its output has a Python traceback with a frame in
  the hub's own `app/` folder: only frame lines exactly as Python prints
  them (`  File "...", line N, in f`) after a heading on a line of its own
  (or after "Hub error: "), up to the exception line, count, paths normalized and
  compared as Windows does (either slash, any case); a project's own
  `app/`, or a hub path quoted elsewhere in the log, doesn't count.
  `execute_run()` makes the first case reliable: any exception, not only
  RunError or OSError, finishes the run as a hub error (125) with the
  traceback on it, and a hub failure after a run that had already failed
  still exits 125 ("Hub error (the run itself exited 1): ..."); the run's
  report (runs/<id>.md) and STATE.md, already written, are written again
  with the hub error where that still works (`runs._reconcile()`). Outside Hub
  Maintenance such a run never goes to the project's agent: Fix and
  retry is refused on the page (`_fix_why_not()`), automatically
  (`_auto_fix()`) and in plans (`_fix_plan_step()`), via `_hub_side()`.
  Its page links to `/projects/<Hub Maintenance>?report=<run id>`, where
  `project_page()` opens the One task tab with `_hub_report_form()`: the
  title "Hub error: run #N in <project> failed in the hub", and a
  description with the task, agent or tool, command, the last 80 lines of
  output and errors (each whole stream redacted before its tail is cut,
  so a PEM block that began earlier is still hidden), and what to do, all
  through `reports.redact()`, which also hides secret options given with
  a space or `=` (`--password "two words"`, `--ks-pass=pass:x`,
  `-storepass -dashed`), a whole `user:pass` argument of `--user` (and of
  every `-u` inside a curl command, also as in `-sSLu`) and a password stuck to `-p` inside a
  MySQL/MariaDB command (`mysql -pSECRET`), each read as one shell argument
  (quotes, `\ ` escapes, a whole quoted option such as `"-pX Y"`) and kept
  within its command (`;`, `&`, `|` end it, a backslash-newline does not);
  `mkdir -p`, `docker -u 1000:1000` and a bare `mysql -p` stay. An out-of-range
  `report` id is ignored.
  Nothing is sent until Dan sends the form; `report` is ignored on other
  projects and for an ordinary failure.
- **Stays on its branch** *(M3 review)*: at startup `_check_hub_projects()`
  prints why if the folder is no longer the hub's own `hub/maintenance`
  worktree (else refreshes its excludes), and `_hub_why_not()` refuses a
  task (`_plan_task`), Make a plan (`start_planner`) or a plan start
  (`_start_plan`) there until it is put back. The Git panel's branch
  actions (new, switch, delete, merge) are refused for this project
  (`_git_action(hub_locked=True)`), and so are GitHub create and link: a
  linked worktree shares the running checkout's remotes. `exclude()` also
  sets `agenthub.branch` (worktree config): `runs._commit()` refuses to
  commit when the folder is on another branch, so an agent that switches
  branches during a run gets a hub error and nothing is committed.
- **Never committed, whatever the ignore files say:** `exclude()` also sets
  `agenthub.neverCommit` (worktree config) to the records' paths. Every
  `runs._stage()` does `add -A`, then `git reset` of those paths, so a
  `!runs/` an agent writes into the hub's .gitignore (which beats the
  excludes file) still commits nothing of them. Other projects don't set
  the key: plain `add -A`. `projects._not_ignored()` drops those paths too,
  so adding the project commits none of them even if a `.gitignore` on the
  reused branch un-ignores them.
