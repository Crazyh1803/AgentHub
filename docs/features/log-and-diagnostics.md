# Log and Diagnostics

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(RV14, 2026-12-20)

A module says something with `from app.log import log` and
`log.warning("...")`: to the console as "Agent Hub: ..." (warnings and worse)
and to `<data folder>/logs/agent-hub.log`, opened by the lifespan once the hub
holds its database (so a failed backup or migration is in it), 1 MB a file with five older ones kept. `execute_run()`
runs inside `about_run(id)`, so each line logged there carries `[run 12]`.
`uvicorn.error` goes to the file too: the traceback of a page that failed.
Name runs by number in a message, not by title. Settings > Diagnostics
(`app/diagnostics.py`) shows a report that is safe to post: counts, failed
runs by number, and of the log's last lines only when, where in the code and
which error (`safe_lines()`), never a message, which may quote anything: in
the file an error's places start with `  @ `, its kind with `  = `, and every
further line of a message with `    | `, so none can pass for another. The desktop's `hub.log` stays as it was:
everything its console would show.
