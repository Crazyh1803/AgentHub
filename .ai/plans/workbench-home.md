# Workbench home page (draft, 2026-12-08)

Source: Dan's "Workbench OS" design doc (2026-12-08). Rather than build a separate
app, the hub's home page turns into the workbench board. Nothing built yet.

## What maps onto what the hub already has

| Design doc | In the hub |
| --- | --- |
| 4 buckets | `projects.status` (the column exists, every project is `active` today): `workbench`, `parked`, `ice`, `live` |
| Squirrel quick-add | The standing **Ideas** project: a capture saves an idea thread *without* asking Qwen. "Make this a project" already exists |
| Next 15-min action, breadcrumb | New `projects` columns `next_action`, `breadcrumb` (Dan's words; STATE.md "Next" stays the agents' section) |
| Maintenance cadence | New columns `check_days`, `checked_at`; OVERDUE / DUE SOON (85%) / OK |
| Git status | `gitops.status()` already gives branch, dirty and ahead/behind |
| GitHub sync | `gh` CLI, as the Git panel does today (no token in `.env`) |
| JSON store + backups | Stays SQLite (stack rule) |
| Tailwind | Theme CSS variables (theme rule) |

Still five concepts: buckets are a project status, the breadcrumb fields are project fields.

## New pieces (each deletable)
- `app/workbench.py`: buckets, the cap, maintenance maths, the board's data.
- `app/scanner.py`: folder health (latest change while skipping `.git`, `node_modules`,
  `.godot`, `build`, `.dart_tool`, `__pycache__`, depth 4; file kinds found; git with a 2 s
  timeout), and finding folders under the scan roots that aren't projects yet.
- `config/workbench.yaml`: `cap: 3`, `scan_roots: [...]`, the cadence choices.
- Card buttons: open in Explorer / VS Code / terminal, only for a project's own folder.
- `web/templates/_workbench.html` + `index.html`: the board; recent runs move below it.

## Steps (each tested and reviewed, then stop)
Done: W1 (2026-12-08), W2 (2026-12-08).
- W1: buckets, cap with "swap with…", breadcrumb fields with save on blur, the new home board.
- W2: squirrel bar (capture into Ideas, no Qwen), Parking lot column lists ideas + parked projects.
- W3: maintenance cadence, badges, "Checked today".
- W4: scanner: folder health on cards, Explorer/VS Code/terminal buttons.
- W5: discovery drawer: unmapped folders under scan roots, and unmapped GitHub repos (`gh repo list`).

## Decided by Dan, 2026-12-08
- **Outside folders are watch-only.** New `projects.watch_only` (0/1). The hub writes
  nothing into the folder (no project.yaml, decisions.md, notes/ or git init). It has no
  task form or agent runs. **Make it a hub project** runs the normal import on it.
  `path` stays unique, so a folder is either watched or imported, never both.
- **Squirrel bar goes into Ideas**, as a thread with no Qwen call.
- **Existing projects start in Parked.** Dan picks the Workbench three.
- **Scan roots:** `~/Coding` and `~/AgentHubProjects` to start, and more can be added or
  removed from the hub's Settings, not only by editing `config/workbench.yaml`.

These are a scope addition outside the v0.3 and phone-access plans; CLAUDE.md's Scope
line gets a dated entry in W1.
