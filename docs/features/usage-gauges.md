# Usage gauges (v0.2)

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

Themes change how usage looks; one fixed data shape keeps them all honest. The hub writes one `usage.json` per agent, and a gauge is a small JS file that draws it: `render(el, usage, theme)`. A theme picks which gauge goes in each slot, so new styles never touch the core.

```json
{
  "agent": "codex",
  "window": "5h",
  "tokens_used": 412000,
  "limit_estimate": 600000,
  "pct_used": 0.69,
  "burn_rate_per_hour": 95000,
  "est_cost_usd": 3.1,
  "confidence": "estimated",
  "updated": "2026-11-16T19:40:00+01:00"
}
```

A car dashboard maps cleanly onto the data, so use it as the default set:

| Gauge | Shows | Why it fits |
| --- | --- | --- |
| Speedometer | Burn rate (tokens per hour) | Rate is what a speedometer reads |
| Fuel gauge | Quota left in the current window | Empty means switch agents |
| Odometer | Total tokens this month | A running total |
| Warning light | Agent near its limit or unavailable | Triggers the router fallback |

Comfy renders these as soft dials and rings. Hackers renders the same data as terminal output: ASCII bars, a scrolling token ticker, a red `QUOTA CRITICAL` blink. Quota limits for subscriptions are estimates, so every gauge shows `confidence` and never pretends a guess is exact.

*(added)* v0.2 step 1, usage readings (`app/usage.py`):

- No model is called and nothing is sent anywhere: each agent's `usage`
  block in `capabilities.yaml` names a reader that reads the CLI's own local
  logs (`logs:` is that folder). Readers are plain functions in `READERS`.
- `codex_logs`: Codex writes its real quota into every session log
  (`token_count` events: `rate_limits.primary` is the 5-hour window,
  `secondary` the week, each with percent used and reset time). The newest
  reading wins, and a window whose reset time has passed reads as 0%.
  Confidence `measured`. Tokens are input minus cached input plus output,
  per session.
- `claude_logs`: Claude Code logs tokens per message but not its quota.
  Tokens are input + output + cache writes (cache reads are left out; they
  would drown out the rest), counted once per message id. The percent is
  tokens against `usage.limits` (`5h`, `week`) that you estimate; without
  them the window shows tokens only and confidence is `unknown`, otherwise
  `estimated`. Windows are rolling (last 5 hours, last 7 days).
- `usage.json` keeps the spec's fields (taken from the fullest window) and
  adds `windows` (both, each with percent, reset time and tokens),
  `tokens_month` (last 30 days) and `note` (why something is unknown).
  `est_cost_usd` is left out: subscriptions have no per-token price.
- Only logs changed in the last 30 days are read, and each file's result is
  cached until the file changes, so a refresh re-reads only what grew.
- `GET /usage` returns the usage strip under the header (plain meters for
  now; the themed gauges are step 2). It re-reads at most once a minute
  (`USAGE_MAX_AGE_S`), "Refresh" forces it, and each reading is also written
  to `data/usage/<agent>.json`.
- Decision: read the logs directly instead of through `ccusage` (spec rule
  5). `ccusage` gives tokens but not Codex's measured quota, and would add a
  Node package downloaded on first use; the two readers are about 150 lines.

*(added)* v0.2 step 2, the gauges (`web/gauges/`):

- `_usage.html` embeds every agent's `usage.json` plus `available` (the
  health check) as JSON, and renders plain meters underneath as the no-JS
  fallback. `gauges.js` reads the theme's `--gauge-style` and lets that style
  redraw each agent with `render(el, usage, theme)`. It redraws after each
  htmx swap (every minute) and when the theme picker loads a new theme.
- A style registers itself: `HubGauges.register(name, {render})`. Adding a
  style is adding a file and a `<script>` line in `base.html`; deleting one
  leaves the plain meters. Styles colour only with the theme variables.
- The four gauges: fuel = quota left in the fullest window (or tokens with
  "no limit known"), speedometer = tokens in the last hour against
  `peak_rate_per_hour` (the busiest hour of the last 7 days), odometer =
  tokens in 30 days, warning = the agent is unavailable or `near_limit`
  (90% of any window, `WARN_AT` in `app/usage.py`).
- `dial` (Comfy): SVG ring, half dial with a needle, digit odometer, a light
  that glows. `terminal` (Hackers): ASCII fuel bar, a scrolling token ticker,
  zero-padded odometer, blinking `QUOTA CRITICAL` or `OFFLINE`. Animations
  stop under `prefers-reduced-motion`.
- CSS and JS links carry `?v=<hub start time>`, so a restarted hub never runs
  on files the browser cached.

*(added)* v0.2, Claude's real quota from the status line:

- Claude Code pipes a JSON blob to its status-line command after each
  message; its `rate_limits` holds percent used and reset time for
  `five_hour` and `seven_day`. `app/usage_tap.py` (standard library only,
  run by Claude Code with plain `python`) saves `rate_limits`, the save time
  and the blob's top-level field names to a snapshot file, atomically, and
  prints `5h N% | 7d N%`. It never raises, so it can't break the status line.
- The `claude_logs` reader reads that file when `usage.snapshot` is set.
  Each window it covers takes the measured percent and reset time and
  replaces the `limits` estimate; confidence becomes `measured`. *(Dan
  2026-12-11)* A window whose reset has passed (or is missing or unreadable) is out of date, not 0%: it is
  skipped (unknown, or the estimate if `limits` has one) and the note says the
  reading is old and what refreshes it, so routing never trusts it. Tokens still come from the logs. A missing or unreadable
  snapshot leaves the log-based reading as it was.
- The snapshot only updates while an interactive Claude Code session is
  open (`claude -p` runs don't drive the status line), so the note gives its
  time. Decision: not polling Anthropic's undocumented OAuth usage endpoint;
  it is unofficial and needs the login token.
- *(RV10, 2026-12-20)* `unread` names the windows that have neither a
  current reading nor an estimate, `unread_since` when they last had one. The
  strip then says "5h: no reading since 15:14" with its own Refresh, also
  while the week's percent is current: a fuel gauge that shows the week must
  not hide that the 5-hour window is unknown. The server writes that line;
  `gauges.js` keeps it under whatever the style draws. The snapshot keeps
  each window's own `read_at`, also once it has reset. The minute's reload
  gives way to a Refresh still asking (`hx-sync`), so its answer lands.
- The user adds the `statusLine` entry to `~/.claude/settings.json`
  themselves (README); the hub never edits CLI settings.
- *(Dan 2026-12-11)* **Asked on demand** (`app/claude_quota.py`): the
  status line only runs in a terminal `claude` session, so with the desktop
  app and `claude -p` it never updated. With `usage.ask: claude` set, the hub
  runs `claude -p /usage --output-format json --max-turns 1 --tools ""
  --model haiku` from an empty temp folder, which the CLI answers itself
  (`local_command: usage`, 0 turns, $0); any other reply is refused, never
  parsed, and stops asking until the hub restarts (a CLI that sent `/usage`
  to a model costs one small call at most: no project instructions, Haiku).
  No JSON or no answer in 45 s can't be shown to be free either, so they stop
  it too; the stop is checked under the ask lock. Refresh shows the problem
  in the panel. "Current session" -> `five_hour`,
  "Current week (all models)" -> `seven_day`; reset times like
  `Dec 12, 4:59pm (Europe/Berlin)` use zoneinfo, else (if tzdata is missing)
  this computer's own zone; a time-only reset already past moves to the next
  local day before converting. A percent without a readable reset is dropped.
  The numbers go to the same snapshot file, with `source: claude /usage`, so
  the reader above is unchanged; a window the reply left out keeps its saved
  reading while that hasn't reset.
  - When: at startup (background thread), on the panel's Refresh
    (`POST /usage/refresh`, same-origin checked; skipped if an ask is going;
    the minute poll `GET /usage` never asks), after a `run_finished` event whose agent reads
    `claude_logs`, and on every `plan_settled` (plan steps don't announce
    themselves). Background asks never queue: one at a time, the rest
    skipped. Each ask then re-reads the gauges (`current_usage(force=True)`).
  - Problems (not on PATH, no JSON, not the free command) are printed and
    leave the last reading; it never raises. Tests turn it off in conftest.

*(added)* v0.2 step 4, the local model worker (`app/adapters/ollama.py`):

- `ollama run <model> --nowordwrap --hidethinking --think=false`, brief on
  stdin. Thinking is off: a thinking model can use its whole answer budget
  thinking and reply with nothing (Dan 2026-12-07). The model
  is a positional argument, so the adapter overrides `command_args()`, and it
  is required: `capabilities.yaml` sets the default (`model`) and the list
  (`models`). With none set, the run fails with exit 2 and says where to set
  it.
- Health check: `ollama list`, which fails while the Ollama server is not
  running. The hub never starts Ollama. Since 2026-12-07 a default `model`
  must be set and the list must name it (`has_model()`; no tag means
  `:latest`, the tag follows the last `/`), so a missing model takes ollama
  out of routing instead of failing every run. `check_health(adapters,
  capabilities_file)` gives each check a copy of the adapter with its default
  model set. An adapter whose check depends on the model says so
  (`health_checks_model`); for one, a model picked on a task is checked
  itself (`main._task_health`), so a missing default doesn't send a task with
  an installed pick to another agent.
- `ollama run` can only answer, not edit files. An adapter may set
  `output_rules`, which replace the brief's "Output rules" (`build_brief(...,
  output_rules=)`); Ollama's ask for the content itself (a file as its path
  plus a fenced block). The run's report is that answer; no files change, so
  nothing is committed.
- *(added, Dan 2026-12-06)* An adapter may also set `extra_rule`: one more
  rule it always gets, also in the planner's prompt (which has no "Output
  rules"; main.py appends it). Codex's: don't start a browser
  (`codex.NO_BROWSER`). Its `output_rules` end with the longer
  `NO_BROWSER_RULE` (check with the project's tests, say what needs a real
  browser), which the planner doesn't get: it answers with JSON only.
- Its stderr is a spinner drawn with terminal control codes; the adapter
  strips them, leaving only real messages.
- Routing: no default or fallback sends work to it; you pick it on the task.
  No usage reader (it is free), so the router never skips it for quota.
- A run takes the one-heavy-job lock (`heavy_job = "qwen"`; see "Heavy-job
  lock" below).

*(added)* v0.3 step 1, Gemini (`app/adapters/gemini.py`):

- Google retired the old `gemini` CLI for individual accounts ("no longer
  supported for Gemini Code Assist for individuals"), so the adapter runs the
  Antigravity CLI, `agy`, signed in with the Google account.
- `agy --print` takes the prompt only as an argument, which would break the
  "brief on stdin" rule. The adapter sends the brief as one stream-json
  message on stdin (`--input-format stream-json`) and reads stream-json
  events back. The run's output is the final `result` event's reply; its
  `usage` fills `tokens_in` / `tokens_out`. A result that isn't `SUCCESS`
  makes the run fail with the CLI's error. Output with no result event is
  kept as it is, and the run fails even if agy exited 0 (it does when
  headless mode denies a permission it can't ask for).
- `--mode accept-edits --sandbox`: edits files without asking. Headless
  mode denies any terminal command no rule allows, so the run also passes
  `--settings {"permissions": {"allow": ["command(*)", "read_file(*)"]}}`
  (this run only, never saved); the sandbox keeps commands from writing
  outside the project, temp folders excepted, like Codex's `workspace-write`.
  Headless mode also denies reading a file outside the project, which ended
  runs with no reply (plans failed as "not valid JSON"), so `read_file(*)`
  lets it read anywhere, as Claude Code and Codex can (2026-12-17).
- Health check: `agy models`, which lists the account's models.
- Routing: last in `routing.yaml`'s `fallback`, after Claude Code and Codex.
  No task type defaults to it; you can also pick it on the task.
- Usage (`agy_usage` reader in `app/usage.py`): `agy` keeps no quota on disk,
  but `agy -p /usage --output-format stream-json` is a local command (no
  model turn, no tokens) that fetches the real 5-hour and weekly limits per
  model group. The reader takes the group named in `capabilities.yaml`
  (`group: Gemini Models`), turns "remaining" into "used", and is
  "measured". It asks `agy` at most every `refresh_minutes` (default 5) and
  reuses the last reading in between, since a call takes a few seconds.
  The router's quota check then covers Gemini like the others.
- Known gaps: when the cached reading expires, the page that triggers the
  refresh waits for `agy` (a few seconds). Its gauges show quota only: no
  burn rate or token totals, since agy's logs aren't read.

### Heavy-job lock *(added, closes a v0.3 known gap)*

`app/heavy_lock.py`. Qwen (Ollama), ComfyUI and Blender share the laptop's
GPU and RAM, so only one runs at a time, machine-wide, together with
agent-kit's `ak-qwen`, `ak-comfy` and `ak-blender`.

- **Who takes it:** an adapter or tool that sets `heavy_job` (`ollama`: qwen,
  `comfyui`: comfy, `blender`: blender). `runs.execute_run` and the MCP
  server call `run_with_lock()` around `run()`; others run as before.
- **The lock:** agent-kit's no-flock form, the folder
  `<temp>/agent-kit/heavy.lockdir` (created atomically, removed on release),
  plus `heavy.info` naming the holder. A second job polls every 2 s.
- **Pids:** Git Bash pids aren't Windows pids, so the hub writes `hub.pid`,
  never `pid` (an ak-* script would take a Windows pid as dead and steal the
  lock). A lock left by a dead hub process is cleared by the next hub job; one
  left by a dead ak-* script is cleared by the next ak-* script, the hub only
  waits for it.
- **Waiting:** a run that waited starts its output with "Waited N s for the
  local GPU lock (held by: ...)". After `wait_minutes` (default 30) it fails
  with exit code 4 and is not run.
- **Freeing memory:** like agent-kit, once it has the lock the hub asks
  Ollama to unload its models (unless the job is qwen) and ComfyUI to free
  its own (unless the job is comfy). Best effort.
- **Settings:** `heavy_jobs` in `config/settings.yaml` (`enabled`,
  `lock_dir`, `wait_minutes`, `ollama_url`, `comfyui_url`), read at each run.
- **Limit:** on Linux agent-kit uses `flock` on `heavy.lock` instead, which
  this folder lock doesn't share.
