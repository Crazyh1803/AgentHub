# The weekly timeline

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added, social pipeline SP4, Dan 2026-12-17)

`app/social_calendar.py`, pure (the clock is an argument). A social
project's timeline is its own `calendar.yaml` (not `project.yaml`, which
the hub never rewrites): `on` (default **off**: the runs use tokens),
`day` and `time` (the laptop's local time), `count` and `formats` (they
override `config/social.yaml` for that project's script runs, by hand or
timed), and `slots` (posting times, `tue 18:00`; SP6 uses them). A file
that can't be used is off, with its problem shown. (YAML 1.1 reads a bare
`on:` key as the boolean `True`; `check()` accepts both.)

- `due(calendar, now, last_week)`: on, this ISO week's moment has passed,
  and this week hasn't started. So if the laptop was off at the moment, the
  week starts on the next tick that week (catch-up); a whole week missed is
  skipped, never made up.
- The hub's record of the week each project last started is
  `data/social_calendar.json` (project uid -> `2026-W52`), outside the
  project so nothing is committed for it. Only a missing file is an empty
  record: one that can't be read, or holds a value that isn't a week, holds
  every start (`StateError`, shown on the board) so no paid week runs twice.
  `calendar.yaml` and the record are written through a new temporary file
  (`mkstemp`), then replaced.
- `_calendar_loop` (a thread from the lifespan, stopped with it) calls
  `_calendar_tick(datetime.now())` once a minute. For each due project it
  admits a trend brief run as the button does (`_admit_social`); if that is
  refused (agent out, project busy...) nothing is recorded, the reason shows
  on the board, and the next minute tries again. The state and calendar are
  read again, the run admitted and the week recorded under `_calendar_lock`,
  which a timeline save also takes, so a timeline turned off can't slip in
  between. The job starts outside the lock; if it can't, the run is closed
  (`fail_run`) and the week's record put back. Each project's turn is
  separate: one failing (shown on its board) never stops the others, and an
  error in the loop itself is printed to the console. The trend run's job carries
  the project's uid: when it saves a brief, `_chain_scripts` checks the
  project is the same one (uid and folder: ids can be reused), that exact
  brief still exists, and, under `_calendar_lock`, the timeline is still on;
  then it admits and runs the week's script run from that brief in the same
  thread. If it is refused or the brief is gone, the trend run's page says
  why.
- The board's **Timeline** (folded; open when there is a problem) shows the
  state, the next start and the last week started, with a form
  (`POST /projects/{id}/calendar`) checked by `social_calendar.check()`.
