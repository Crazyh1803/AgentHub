# Tasks and runs

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added)

*(RV11, 2026-12-20)* The run lists (`list_runs()`, `recent_runs()`) read
`LIST_QUERY`: every column they show, never the output, log, diff or task
text. `get_run()` and `whole_runs()` (the Ideas page) read everything.

`app/runs.py` holds the task and run queries and `execute_run()`. In v0.1
sending a task creates one task and one run.

1. The task form on the project page (title, description, type, agent or
   `auto`) has two buttons. "Preview brief" (`POST /projects/<id>/brief`)
   routes and packs without storing anything. "Send to agent"
   (`POST /projects/<id>/tasks`) routes, packs, inserts the task and the run
   row, starts the run as a FastAPI background task and redirects to
   `/runs/<id>`.
2. A project runs one task at a time; a second Send is refused while a run
   is in progress. If no agent is available nothing is created.
3. `execute_run()`: write the brief to `runs/<id>-brief.md`; commit
   `hub: snapshot before run <id>` (always, because the brief file is new);
   run the adapter; `git add -A` and record the diff and changed files
   against the snapshot commit (*(v0.3)* with `config/gitattributes` as
   git's `core.attributesFile`, so STL, G-code, 3MF, OBJ, GLB and .blend
   files show as "Binary files ... differ" instead of their text; they are
   still committed); write `runs/<id>.md` (agent and routing
   reason, times, exit code, output, stderr, diff); commit
   `hub: run <id> - <task title>`; save the result on the run row.
   `brief_path` is the brief file, relative to the project.
4. Task status: `pending`, `running`, then `done` (exit code 0) or `failed`.
   A hub-side failure (git, files) is recorded as exit code 125 with
   `Hub error: ...` in `stderr`; it is never raised. Runs left unfinished by
   a hub restart are marked failed the same way at startup.
   Nothing starts them again by itself (RV17): the page of such a run
   (`runs.was_cut_off()`) says so and, for an agent's task sent from the task
   form (`engine._plain_task()`), offers **Run again**. `POST
   /runs/<id>/run-again` reads the task, agent and model from the run itself,
   refuses once it was sent again (`retried_as()`), and holds the agent
   (`expect_agent`: routing that now picks another refuses). A tool's run
   (a pipeline step among them), a plan's step, a planner run or a hub-only
   run is started again where it came from.
5. After the run the asset index is rescanned.
6. The run page polls `GET /runs/<id>/status` every 2 seconds until the run
   has finished. The project page lists its runs, newest first.
