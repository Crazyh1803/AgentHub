# Phone access: Tailscale + Telegram (2026-12-07; built, steps PA1-PA8)

**Goal.** Dan can use the hub from his Android phone. The hub tells him when a
run finishes, fails or needs an approval. He can start tasks and plans, and
approve plan steps, from a chat. A link in each message opens the full hub page
on the phone.

**Two halves, each optional.**
- **Tailscale (the full hub on the phone).** `tailscale serve` proxies
  `https://<laptop>.<tailnet>.ts.net` to the hub on `127.0.0.1`. Only Dan's own
  devices can reach it. The hub keeps listening on `127.0.0.1` only
  (`app/desktop.py`: "never another interface: the hub has no login"). Tailscale
  is the login, so the hub needs no auth code.
- **Telegram bot (notifications and quick commands).** The bot fetches its
  messages from Telegram with long polling (`getUpdates`). There is no webhook,
  no public URL and no open port. It acts only for one chat id from config;
  every other chat is ignored and logged.

They connect through one setting, `hub_url`. When it is set, every bot message
links to the hub page it is about. When it is empty, the bot works without
links. Without the bot, Tailscale still gives the full hub.

**Why not the alternatives (decided 2026-12-07).**
- WhatsApp needs a Meta Business account, a public HTTPS webhook and message
  templates.
- Signal is only reachable through unofficial `signal-cli` (Java, its own
  number).
- SMS (Twilio) costs money per message and needs a public webhook.
- A native Android app needs the same network path and API plus its own auth,
  and does nothing a PWA plus Telegram can't.
- ntfy isn't needed, because Telegram already pushes notifications.

**Still five concepts.** A Telegram command makes a Task and a Run like the
web form does. The bot is an interface, not a new concept.

## Rules for every step
- The bot never does more than the web UI can. It calls the same functions:
  same routing, same quota checks, same busy lock (`_busy()`), same packer.
- Anything that spends tokens is confirmed with a button before it starts.
- Secrets go in `config/telegram.local.yaml` (git-ignored), with
  `config/telegram.example.yaml` committed. No token in code, logs or run
  records.
- Messages never contain file contents, raw output or secrets: only titles,
  status, agent, exit code, file names changed, and a hub link. Reports,
  stdout and stderr stay in the hub (review 2026-12-08: truncation does not
  keep secrets out).
- Each module is deletable. Removing the Telegram import from `main.py` removes
  the bot, and the hub runs as before.

## Modules
- `app/phone/telegram.py`: the Telegram API client (send, edit, answer button,
  getUpdates). Standard-library `urllib.request`, so no new runtime dependency
  (`httpx` is only a test dependency) and no bot framework.
- `app/phone/bot.py`: the poll loop, the chat-id check, command parsing and
  dispatch.
- `app/phone/notify.py`: the run and plan events it listens to, turned into
  message text and links.
- `web/static/manifest.webmanifest` plus an icon: the PWA. Mobile CSS goes in
  the existing stylesheets, using theme variables only.

## Steps (each one: tests, show the diff, stop for review)

**PA1. One way to start a task. Done 2026-12-08** (`task_form()`,
`start_planner()`; `tests/test_start_shared.py`). `_start_task(background, project, form)` in
`app/main.py` already holds the core of the task form. Check that it has no
request-only dependencies. If it does, move them out, so the bot can call it
with a plain dict (`title`, `description`, `type`, `agent`, `follows`) and get
the same result and errors (busy, quota, unknown agent). Plans get the same
check, for the code around `app/main.py:982`.
Tests: start a task through the function with a plain dict. A busy project
gives the busy error.

**PA2. Tailscale and `hub_url`. Done 2026-12-08** (code and tests; the real check on the phone is Dan's, below). Add `hub_url:` (empty by default) to
`config/settings.yaml`, plus a helper that builds page links (`run_link(id)`,
`plan_link(id)`, `project_link(id)`) and returns `None` when it is empty. Add a
README section for Dan's one-time setup: install Tailscale on the laptop and
phone, run `tailscale serve --bg <port>`, and paste the `ts.net` address into
Settings. The hub itself does not change how it listens.
Two guards first (review 2026-12-08):
- **Tailnet access policy.** `tailscale serve` reaches every device in the
  tailnet by default, and a new grant does not cancel broader ones. The README
  setup replaces the default allow-all policy, and removes or narrows every
  rule that covers the hub's Serve port, so only Dan's own tagged devices
  reach it. Serve is turned on only after a device outside the grant is
  shown to be denied.
- **Same-origin POSTs.** The hub has no CSRF check today (only `/hub/quit`
  checks the Host). Add middleware that refuses a state-changing request whose
  `Origin` (or, without it, `Sec-Fetch-Site: cross-site`) is not the hub's own
  host. This also closes the same hole on `localhost`.
Tests: link helper with and without `hub_url`; a cross-origin POST is refused
(403); a same-origin POST and an htmx POST still work; a POST with no Origin
from a non-browser (the test client) still works.
Real check: open a run page on the phone over Tailscale; a device outside the
grant cannot.

**PA3. Phone layout. Done 2026-12-08** (checked at 375 px on home, runs, plans, projects with the Play menu open, and Settings; icons were added later by plan 585). Make these pages usable at 375 px wide: run detail, plan,
and project (task form, recent runs, Git tab), plus the sidebar collapsing to a
menu. Add a PWA manifest and icon so the hub can go on the home screen. Use
CSS variables only, and add no build step.
Check: the browser pane at the `mobile` preset, then on the phone.

**PA4. Bot, outgoing. Done 2026-12-08** (`app/events.py`, `app/phone/`; `tests/test_phone_notify.py`; the real check is Dan's). Add `config/telegram.example.yaml` (`token`,
`chat_id`, `notify: [run_done, run_failed, approval_waiting]`), and add
`config/telegram.local.yaml` to `.gitignore`. The bot
starts with the hub only when the local file exists. It notifies on run
finished (title, agent, file names changed, pass/fail, link), run failed
(exit code and link, no stderr), and plan step waiting for approval. A `/start` from an
unknown chat replies with that chat's id once, so Dan can copy it into config,
and does nothing else.
Only private-chat updates are handled (`chat.type == "private"`), so adding
the bot to a group does nothing.
Tests: message text from a fake run, an unknown chat is ignored, a group chat
is ignored, a missing config means no bot, no token appears in logs, and a
run whose stderr holds a fake secret sends a message without it (fake Telegram
client).
Real check: run a small task and get the message.

**PA5. Bot commands. Done 2026-12-08** (`app/phone/commands.py`, `chat.py`, `main.phone_hub()`; `tests/test_phone_commands.py`; the real check is Dan's).
- `/status`: busy projects and the runs in progress.
- `/runs [project]`: the last 5 runs, with links.
- `/new <project> <title>` (more lines become the description): the project
  is matched by name, and a near miss replies with buttons to choose. Type and
  agent come from normal routing; `type=` and `agent=` override them. A
  confirmation shows the project, title and routed agent, then Start / Cancel.
- `/plan <project> <goal>`: makes a plan draft like the Plan button, with the
  same confirmation.
- A reply to a "run finished" message makes a follow-up task on that run,
  with the same confirmation.
- Each confirmation is single-use: Start consumes it atomically before the
  run starts, so a double press or a redelivered update never starts the task
  twice, even after the project is idle again (review 2026-12-08).
- The PA1 functions raise FastAPI's 404 `HTTPException` when the project was
  deleted or moved after it was chosen (same as the web). The bot catches it
  and replies "that project is gone".
- The bot's scheduler runs the job on a thread. If starting it fails, the PA1
  functions already mark the run failed (`_schedule()`), so the project is not
  left busy.
Tests: the command parser (name matching, overrides, multi-line); Start calls
the PA1 function and Cancel does nothing; a replayed Start starts nothing; a
vanished project gives a reply, not a crash.

**PA6. Buttons on plan steps. Done 2026-12-08** (`approve_plan()`, `plan_step()`, `notify.plan_offer()`, `Chat.offer()`; `tests/test_phone_plans.py`; also typed approve / retry / skip for Beeper). A "waiting for approval" message gets Approve
/ Run / Skip / Open. Pressing one calls the same code as the plan page's
buttons. A button on a stale message (the plan changed since) answers "plan
changed, open it" and does nothing.
Tests: each button with a fake plan, and the stale-message case.

**PA7. Keep-awake while plugged in (Dan, 2026-12-08). Done 2026-12-08** (`app/keep_awake.py`; `tests/test_keep_awake.py`). While a run is
active or a plan is running *and* the laptop is on AC power
(`GetSystemPowerStatus().ACLineStatus == 1`), ask Windows not to sleep
(`SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)`). Release it
when idle or when the charger is unplugged; check power each time the run
state changes and every 60 s while busy. On battery, the laptop sleeps as
usual. Turned on by `phone.keep_awake: plugged_in` in settings (`off`
disables it). Not Windows: a no-op.
Tests (Windows calls mocked): on while busy and plugged in; off while busy on
battery; released when the charger is unplugged mid-run; released when
idle.

**PA8. Real check. Done by Dan.** Away from the laptop, on mobile data: get a "run
finished" message, open its link, start a task with `/new`, approve a plan step
with a button, and confirm a message from another chat does nothing. Record it
in BUILD_PLAN.md like GH6.

## Open questions for Dan
1. ~~Bot name and chat~~ Decided 2026-12-08: a private chat with the bot.
   `chat_id` is that private chat; group and channel updates are ignored.
2. ~~Daily cap~~ Decided 2026-12-08: no cap. Runs started from Telegram
   follow the same quota-aware routing as the web UI, plus the Start button
   confirmation.
3. ~~PA7 keep-awake~~ Decided 2026-12-08: only while plugged in.
