# Phone access

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added, PA1, Dan 2026-12-07)

Plan: `.ai/plans/phone-access.md`. The phone bot (later steps) starts work
through the same functions as the web forms, never through its own copy:

- `_start_task(background, project, form)`: a task and its run. `form` is
  a full task form; `task_form(title, ...)` fills the web form's defaults
  (type `code`, agent `auto`).
- `start_planner(background, project, description)`: a planner run, as the
  Plan form does (`POST .../plans`). Returns `(run id, None)` or
  `(None, why not)`. Not to be confused with `_start_plan()`, which runs an
  approved plan.
- `background` is anything with FastAPI's `add_task(fn, *args)`, so the
  bot can pass its own scheduler. Busy checks, routing and quota are the
  same as from the web. If `add_task` raises, `_schedule()` ends the recorded
  run as failed (`runs.fail_run()`), so the project is not left busy.
- Both raise FastAPI's 404 `HTTPException` when the project was deleted or
  moved after it was chosen, as the web routes do.

**Reaching the hub (PA2).** The hub still listens on 127.0.0.1 only.
`tailscale serve` proxies the laptop's tailnet HTTPS address to it (README:
"From your phone"). `hub_url` in `config/settings.local.yaml` (Settings > General,
`POST /settings/hub-url`, checked by `settings.clean_hub_url()`) is that
address; `main.hub_url()` returns the value in memory, and saving it needs
no restart. `app/phone/links.py` builds page links from it and returns None
when it is empty.

**Project links by uid (2026-12-09).** SQLite may give a deleted project's
id to the next new one; the uid never is. So every project link a page,
redirect or phone message writes is `/projects/<uid>[/...]`, and
`app/uid_paths.py`, ASGI middleware outside `watch.Guard`, rewrites it to
`/projects/<id>[/...]` before routing: the routes keep `project_id: int`.
A segment FastAPI would read as an int (`5`, `+5`, `5.0`) is refused (404),
so an old link can't reach a project that took its id; an unknown uid is
404 too. Literal routes (`POST /projects`, `/projects/import`) pass
untouched. The asked uid is kept in `uid_paths.asked_uid` (a ContextVar)
and `_project_or_404()` refuses a row without it, so a project deleted and
its id reused between the lookup and the route is not acted on. A redirect
Starlette builds from the rewritten path (trailing slash) is turned back to
the uid. Forms that name another project (the board's swap choice, Send to
project's target) and Settings' `?project=` send the uid too; only the
sidebar's `?current=` highlight still uses the id. Tests: the
`client` fixture (`UidClient` in `conftest.py`) turns `/projects/<id>` into
the uid so route tests stay readable, `conftest.link(id)` is a project's
link as pages write it, and `tests/test_uid_paths.py` uses a plain client.

**Same-origin check (PA2).** `app/same_origin.py` is ASGI middleware with
two checks, before any route runs:
- **Host:** any request whose Host is not a loopback name (any port) or
  `hub_url`'s host is refused (403), reads included. This blocks DNS
  rebinding. Tests add `testserver` through `same_origin.EXTRA_HOSTS`
  (autouse fixture in `conftest.py`).
- **Origin:** a POST, PUT, PATCH or DELETE is refused unless its `Origin` is
  exactly `http://<Host>` or `hub_url`'s origin. `Origin: null` is refused,
  and so is `Sec-Fetch-Site: cross-site` when there is no Origin. A request
  with neither header (the desktop window's quit, scripts, tests) passes.

**Phone layout (PA3).** One `@media (max-width: 700px)` block at the end of
`web/base.css` puts the page in one column and moves the horizontally
scrollable usage strip below the logo and buttons. The projects sidebar
is hidden until the header's **Parking lot** button (`toggleMenu()` in
`sidebar.js`, class `menu-open` on `<html>`, not remembered) opens it.
Detail lists stack, and tables, `pre` and the gauges scroll inside their own
box. `GET /manifest.webmanifest` serves `web/manifest.webmanifest` as
`application/manifest+json`, with home-screen icons under `/static/icons/`.
`GET /favicon.ico` serves the graphic-only `web/icons/agent-hub.ico` as
`image/x-icon` and returns 404 if the file is missing. The page shell adds the
asset version to its logo, favicon and Apple touch icon URLs.

`hub_url` lives in memory (`main.settings`); the Settings route saves the
file and replaces it, so the check never reads a half-written file. A
recorded run whose agent setup (`_prepared()`) or scheduling fails is ended
as failed.

**Telegram messages (PA4).** `app/events.py` is a list of listeners: core
code calls `emit()` and nothing happens unless someone listens.
`execute_run()` emits `run_finished` after saving the run (unless
`announce=False`), and so does `fail_run()`. A plan's steps run with
`announce=False` (one step of a draft run alone is announced), and
`plans.finish()` emits `plan_settled` once when the plan ends `done` or
`attention`. `app/phone/`:
- `telegram.py`: the Bot API client, standard-library `urllib`. The token
  is in every URL, so its errors (`TelegramError`) have it replaced.
  Certificates: Windows' list plus `certifi`'s (a requirement) when installed;
  Python's view of the Windows list alone can't verify Telegram's chain.
- `notify.py`: an event to `(kind, text)`, then a queue and a sender
  thread (one retry). Text is title, project, agent, exit code, file names
  and a `hub_url` link: never output, stderr or reports (except, since R6,
  summary lines and questions, made safe: see Reports and questions). A finished
  planner run whose plan file is a draft reads "Plan ready for your
  approval" with the plan link.
- `bot.py`: `config/telegram.local.yaml` (git-ignored; copy
  `telegram.example.yaml`): `token`, `chat_id`, `notify` (kinds `run_done`,
  `run_failed`, `approval_waiting`). `start()` runs from the lifespan and
  does nothing without a token. A long-polling thread handles private chats
  only. Until `chat_id` is set, `/start` replies with the chat's id, once
  per chat; after that every other chat is ignored and logged. Failed
  polls wait longer each time (5 s doubling to 5 min, or Telegram's own
  `retry_after`); a refused token (401/403/404) stops the bot. The lifespan
  calls the function `start()` returns, which unsubscribes and ends both
  threads.
**Bot commands (PA5).** `app/phone/commands.py` parses messages
(`/status`, `/runs`, `/new`, `/plan`, a reply to a run message) and matches
project names (longest exact prefix of words, any case; else `difflib` near
misses). `Hub` lists what the bot may do; `main.phone_hub()` fills it with
the web's own functions: `_plan_task()` for the preview, `_start_task()`
and `start_planner()` with a thread scheduler (`_Threads`), `_busy()`, and
a 404 turned into "that project is gone". Tools the web keeps to its own
pages (`in_plans` false, the installer) are refused. `app/phone/chat.py`
holds the conversation: a preview with Start / Cancel, kept under a random
token for an hour; Start pops it under a lock before anything starts, so
it works once. Start previews again first and asks again if routing would
now pick another agent, and passes the confirmed agent to `_start_task()` /
`start_planner()` (`expect_agent`), which refuse before recording a run if
routing picks another. `/plan` keeps `type=` and `agent=` in its goal.
Typed answers (Beeper shows no buttons, Dan 2026-12-08): "yes", "no" or a
choice's number answer the question they reply to (`Chat._asked`, by
message id), else the latest open one (`Chat._open_latest()`), through the
same `_press()` as its buttons, so they are single-use and expire alike. A
reply to a run message is always a follow-up.

**Plan buttons (PA6).** `approve_plan()` and `plan_step()` in `main.py` are
the plan page's Approve and step buttons, moved out of their routes so
`phone_hub()` calls the same code (never `htmx`, so a step that installs a
tool still starts only from the page; only retry and skip). For an
approval_waiting message, `notify.plan_offer()` reads the plan (a draft, or
its first failed step) with `plans.fingerprint()`, a hash of the whole plan
file; `Chat.offer()` keeps it as a pending `plan_action` and gives the
buttons (and a link button, Open) and hint; `Chat.bind()` ties the sent
message to it. Approve / Retry / Skip run once, and only if the fingerprint
is unchanged: `approve_plan()` / `plan_step()` take it as `expect` and
`plans.start_unchanged()` checks it again under the plan lock as the plan
is written as started, so a web edit in between is never overwritten.
"approve" is a plan word only and "yes" a task word only. With two plan
messages open, a typed answer must be a reply to one. The other way round,
the plan page's Save (and Give to agent on a draft) writes only if the
saved plan still has the fingerprint it was read with
(`plans.write_draft_unchanged()`), so an approval that landed meanwhile is
never overwritten. An offer's token is made when its message is sent, and
dropped if the send fails. A plan message becomes the latest question only when no other
is open. `plan_settled` now carries the plan's `folder`. The bot's `Project` carries the uid and path, and
`phone_hub()` refuses one whose id now names another project. A reply is a
follow-up only if the run's title still matches the message. `Bot` passes
only Dan's private chat to it, and a button counts only when both its
message's chat and its presser are Dan.

Deleting `app/phone/` and `app/phone_view.py` removes the bot: `main.py`
loads both with `core.optional()` and starts no bot without them (RV18,
`tests/test_optional_modules.py`).

**Keep awake (PA7).** `app/keep_awake.py`, started from the lifespan with
`settings.keep_awake` (`phone.keep_awake`: `plugged_in`, the default, or
`off`; YAML's bare `off` reads as false and counts as off). One watcher
thread asks Windows not to sleep
(`SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)`) while
`main._hub_working()` (a run in progress, or a plan or pipeline running) and
`GetSystemPowerStatus().ACLineStatus == 1`, and lets go otherwise. Windows
ties the request to the calling thread, so the watcher makes every call. It
checks every 15 s, at once on `run_started` / `run_finished` /
`plan_settled`, and again 2 s after (a plan or pipeline lets go of its
project just after its last event); a failed check lets go, and a call
Windows refuses (returns 0) is logged and tried again at the next check. Not Windows: `NoPower`, nothing happens. It is not part of
`app/phone/`: deleting the module and its lifespan line removes it.
