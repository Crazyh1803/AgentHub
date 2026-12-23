# Workbench board

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added, W1, Dan 2026-12-08)

The home page opens with a board (`.ai/plans/workbench-home.md`, from Dan's
"Workbench OS" design). Still five concepts: a bucket is a project's `status`,
the notes are project columns.

- **Buckets** (`app/workbench.py`, `BUCKETS`): Workbench, Parked, On ice, Live.
  Any other status (the old `active`) shows as Parked. Standing projects
  (Ideas, Sketchbook) are not on the board. Cards are most recently active first.
- **Cap:** `config/workbench.yaml` `cap` (default 3, read at each use).
  `POST /projects/<id>/bucket` (`bucket`, optional `swap_with`) moves a card and
  returns `_workbench.html`. Onto a full Workbench it raises `WorkbenchFull`
  and the board comes back asking which Workbench project makes room; that one
  takes the newcomer's old bucket. The other buckets have no cap.
- **Notes:** each card has Next 15 minutes (one line, 200 characters) and a
  Breadcrumb (2000). They save on change (blur) or Ctrl+Enter to
  `POST /projects/<id>/note` (`field`, `text`), which returns a fading
  "Saved". Workbench cards show them open, other cards behind Notes. These are
  Dan's words; STATE.md's Next stays the agents' section.
- **Auto breadcrumb** *(2026-12-09)*: `app/crumbs.py` listens on
  `app/events.py` (started and stopped in the lifespan). On `run_finished`
  and `plan_settled` it replaces the breadcrumb, Dan's own text included (his
  choice: the newest wins), with one line, "9 Dec, run 333: <title> (agent,
  done|failed)." plus "Asked: <description>" when it differs from the title,
  or "9 Dec, plan 308 done|needs you: <summary>", and then "Next (STATE.md):
  <first line under `## Next`>" when there is one. No tokens. A plan's steps
  are not announced, so a whole plan writes once, when it settles. Dan can
  type over it as before.
- **Squirrel bar** *(W2)*: one line at the top of the board. `POST /squirrel`
  (`text`) calls `ideas.capture()`, which saves the idea in the standing Ideas
  project as a new thread with no agent call: a `docs` task with status `done`
  and a finished run whose agent is `note` (exit 0, no output). The title is
  the first line, cut at a word to 80 characters; the whole text (4000 max) is
  the description when longer. The bar (`_squirrel.html`) sits above the
  board, not in it, so a board refresh never clears a draft; on success the
  response's `HX-Trigger: squirrel-saved` clears it, on an error it stays.
  The Ideas page shows a captured idea's whole text at once, and
  `runs.retried_as()` skips `note` runs. Reply, Ask Qwen and Make this a project work on a captured
  idea as on any other; code that looks up a run's agent already checks it is
  an adapter or tool, so `note` runs are never retried or counted.
- **Parking lot** *(W2)*: the Parked column. Above its projects it lists the
  newest open ideas (`ideas.open_ideas()`: threads not promoted, at most
  `PARKING_IDEAS` = 8), each linking to its thread on the Ideas page, plus
  "All N ideas" when there are more. Only run ids, titles and follow-ups are read for it.
- **Check-ins** *(W3)*: a Live card has a badge, an interval list and
  Checked today (`_checkin.html`). `POST /projects/<id>/cadence` (`days`, one
  of `config/workbench.yaml` `cadences`, default 30/60/90/180/365, or empty
  for none) sets `check_days`; the first interval also sets `checked_at` to
  now, so a new interval is not overdue at once. `POST /projects/<id>/checked`
  sets `checked_at` to now. `workbench.due()`: whole days since `checked_at`;
  Overdue at the interval (or never checked), Due soon at 85% of it, else OK.
  The badge says its state in words ("Overdue 4d", "Due soon · in 5d",
  "OK · due in 42d"). Live sorts by days left, projects with no interval
  last, and its heading counts the overdue ones. The interval stays when a
  project leaves Live; only Live shows it.
  Clearing an interval starts no clock. `cadences` must be a list of whole
  days (1-3650), else the defaults. Every control that replaces the board has
  `hx-indicator="#workbench"` and `hx-disabled-elt` (every input, textarea,
  select and button on the board), and `base.css` stops clicks on the board
  while `#workbench.htmx-request`, so no click or note save is queued on a
  control about to go. A Live card with no readable last check says
  "Overdue · never checked".
- **Folder line** *(W4)*: each card loads `GET /projects/<id>/health` after the
  board draws (`hx-trigger="load"`), so a slow folder never holds the board.
  `scanner.health()` walks the folder to depth 4, skipping build and cache
  folders (`SKIP_DIRS`) and stopping at 20,000 entries ("partial"), for the
  newest file time and the kinds of work (`KINDS`: Godot, OpenSCAD, STL,
  Flutter...). A repo gets one `git status --porcelain=v2 --branch` with a 2 s
  timeout (`GIT_OPTIONAL_LOCKS=0`, no prompt, `-c core.fsmonitor=false` so a
  repo's config never starts a program): branch, uncommitted files,
  commits ahead of upstream. Results stay in memory for 5 minutes; Rescan
  (`?fresh=1`, also on a missing folder) looks again; an older scan never
  replaces a newer one in the cache. Nothing is stored. A missing folder (moved,
  drive unplugged) shows "Folder not found" instead of an error.
- **Open in** *(W4)*: Files, VS Code and Terminal buttons post to
  `POST /projects/<id>/open` (`target`). `opener.open_folder()` only opens the
  project's own folder (looked up by id; no path comes from the request),
  through `launch.start()`: `explorer.exe` (`xdg-open`/`open` elsewhere);
  VS Code's `Code.exe` found next to the `code.cmd` on PATH, so a folder name
  never passes through cmd.exe; Windows Terminal `wt -d`, else (or for a
  folder with `;`, which wt reads as a command separator) a new PowerShell console
  (`launch.start_console()`: `launch.py` is where windows meant to be seen start). VS Code's button hides when it is not installed. From
  the phone these open on the laptop.
- **Watch-only projects** *(W5, `app/watch.py`)*: a projects row with
  `watch_only = 1` for a folder Dan wants on the board without making it a
  hub project. The hub writes nothing into it and never deletes it
  (`delete_project()` refuses the folder; Settings offers only "forget").
  `watch.Guard`, a middleware, answers 409 to every
  `POST /projects/<id>/<action>` on one except the board's own (`ALLOWED`:
  bucket, note, cadence, checked, open, pin, delete, adopt), and to every
  `GET /projects/<id>/<page>` but `health` (`ALLOWED_GET`): no Play (a cloned
  repo's HTML on the hub's own address could act on the hub), Git panel or
  assets, so no route can write there or serve its files by mistake. It
  matches the request against the app's routes and reads the id with
  pydantic's int validator, as FastAPI does, so "+5" or "5.0" can't get past; `_start_task()` and `start_planner()` refuse it too
  (the phone calls them directly) and the phone and Send to project don't
  list it. Its page shows only `_watch_only.html`: **Make it a hub project**
  (`POST .../adopt`, `watch.adopt()`, under `_admission` with the project
  claimed) runs `import_project(..., adopt_id=)`: it adds what is missing and
  updates the same row in place (uid re-checked under the lock; id, uid and card kept; name rule as for any
  import), and a folder with no repo gets one whose first commit holds only
  the hub's files, never what was there. On failure the hub's files are
  removed and the row stays watched. Cards say "watched".
- **Discover drawer** *(W5, `app/discover.py`)*: a `<details>` under the board,
  loaded on first open (`GET /discover`). Folders straight under the scan
  roots that aren't projects (no hidden, build or `*.worktrees` folders), each
  with Watch (type guessed from its name, bucket). `POST /discover/watch`
  accepts only a folder the drawer itself offers. GitHub repos come from
  `gh repo list` (owner from `config/github.yaml`, archived left out), minus
  any repo a project or found folder has as its origin (read from
  `.git/config`, no git run). **Clone and watch** (`POST /discover/clone`)
  runs `gh repo clone` into a new folder under a scan root and watches it;
  **Park as idea** captures `GitHub: owner/name` into Ideas. If gh is
  missing or signed out the drawer says so and still lists folders. A change
  answers `HX-Trigger: projects-changed`, so the board and sidebar reload.
- **Scan roots** *(W5)*: `config/workbench.yaml` `scan_roots` (default
  `~/Coding`, `~/AgentHubProjects`), edited in Settings > General
  (`_scan_roots.html`, `POST /settings/scan-roots/add|remove`):
  `discover.change_roots()` reads, changes and saves under a lock;
  `save_roots()` saves it in `config/workbench.local.yaml`. A root must be an existing absolute folder.
- The board reloads from `GET /workbench` on the `projects-changed` event, so a
  new project appears (in Parked) without a page reload. Recent runs move
  below the add-project buttons.
