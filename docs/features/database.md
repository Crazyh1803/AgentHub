# Database

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added)

One SQLite file at `db_path`, created on startup by `app/db.py` (plain
`sqlite3`, foreign keys on). *(RV13, 2026-12-20)* It changes by the numbered
`MIGRATIONS` in `app/db.py`: `PRAGMA user_version` says how many a database
has had, and each runs once at startup, in one transaction. Add to the end;
never change a released one. (`ADDED_COLUMNS` did this before RV13 and only
serves older databases.) `backup.before_start()` makes a backup whenever one
is due, a failed one leaves the database as it was, and a database with more
migrations than this code knows is refused (`NewerDatabase`). A file that is
mostly empty afterwards is compacted. Timestamps are ISO 8601 text in UTC; pages
show them in the computer's local time (the `local_time` template filter).

*(R3)* `runs.may_ask` (the hub let the run ask first) and `runs.answers`
(the run whose questions this run answers, written in the run's own insert,
indexed as `runs_answers`); a task's status may be `questions`.

**Backups and restore** *(RV2, 2026-12-20, `app/backup.py`)*. One zip per
backup in `<data folder>/backups` (`backups.folder` in settings): `hub.db`
through SQLite's backup call, `config/*.local.yaml`, `manifest.json` with the
code it was made under. Made by `before_start()` in the lifespan, before
`init_db()`, when the hub's commit isn't the newest backup's; by a daily
timer; before a restore; and by Settings > Backups (`POST
/settings/backups/make`). Each is checked (`quick_check`, the zip's sums)
before it counts, and only then are older ones removed: the newest `keep`
daily ones stay and as many others. A failed daily backup shows on every
page. Without the one before new code the hub doesn't start (it first tries
beside the database when the chosen folder fails): `main.start_problem` says why.

Restore never swaps the file under a running hub: `POST
/settings/backups/restore` stops it as Restart hub does, and the restart
helper runs `python -m app.backup restore FILE --then <the hub's command>`.
That takes the database's lock, checks the backup, backs up the current state
(a damaged database is moved aside instead), swaps the file, and starts the
hub whether it worked or not; `last-restore.json` tells the page which.
A swap that fails is undone.

`id_floor` holds the highest run number ever used (a trigger raises it with
every run, a restore to the highest the old database or the projects' folders
show), and every insert into `runs` takes its id from `db.NEXT_RUN_ID`: run
numbers name files in the projects' folders, so none may be used twice, not
even after its project was deleted.

Deleting a project (`POST /projects/<id>/delete`, `delete_project()`)
removes its row, and the foreign keys remove its tasks, runs and assets. The
folder stays on disk unless the "also delete the folder" box is ticked, and
the hub only ever deletes a folder inside `projects_root`. A project with a
run in progress cannot be deleted.

| Table | Columns |
| --- | --- |
| `projects` | `id`, `name` (unique), `type`, `status` (the workbench bucket: `workbench`, `parked` (default), `ice`, `live`; W1 moved the old `active` to `parked` at startup), `pinned` (0/1, default 0: kept at the top of the sidebar), `path` (unique), `created_at`, `uid` (GH1: 32 hex characters, unique, never reused; set on create/import, by a trigger for any insert without one, and at startup for older rows), `next_action`, `breadcrumb` (W1: Dan's own notes, default `''`; since 2026-12-09 also written by `app/crumbs.py` after each run or plan), `check_days` (W3: check-in interval in days, NULL: none), `checked_at` (W3: last check, UTC), `watch_only` (W5: 0/1, a folder the hub only watches) |
| `tasks` | `id`, `project_id`, `title`, `description`, `type` (`code`, `review`, `docs`, `other`), `agent` (adapter or tool name, or `auto`), `status` (`pending`, `running`, `done`, `failed`), `created_at`, `follows_run_id` (the run a follow-up continues; NULL for a new thread) |
| `runs` | `id`, `task_id`, `agent`, `started_at`, `finished_at`, `duration_s`, `exit_code`, `model` (NULL: the CLI default), `brief_path`, `files_changed` (JSON list), `tokens_in`, `tokens_out`, `tokens_cached` (RV6: the part of `tokens_in` that was cached; NULL in any of the three: unknown), `command` (tool runs: the command line the hub ran; NULL for agents), `accepted` (RV8: Dan's word on the result: 1 accepted, 0 rejected, NULL not said), `accept_reason` |
| `run_texts` | `run_id`, `stdout`, `stderr`, `diff` (RV13: a run's long texts, compressed; written by `save_texts()`, read in SQL as `unpack(stdout)` on a `db.connect()` connection. A diff over 1,000,000 characters is cut with a note; the project's git history has all of it) |
| `id_floor` | `one` (always 1: a single row), `runs` (RV2: the highest run number ever used) |
| `assets` | `id`, `project_id`, `path` (relative, unique per project), `type`, `size`, `tags` (comma-separated) |

A run row is inserted when the run starts, so its id exists for the snapshot
commit and `runs/<id>.md`; the result columns are filled in when it ends.
Deleting a project deletes its tasks, runs and assets rows (not its folder).
