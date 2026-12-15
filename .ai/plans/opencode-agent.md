# OpenCode as an agent: local open models that edit and test (steps OC0-OC6)

Status: proposal, 2026-12-14. Needs Dan's go-ahead before OC1: OpenCode is not
in the v0.2/v0.3 lists, phone access, workbench or Sculta plans.

## Why

Today the `ollama` agent only answers: `ollama run` returns text, cannot edit
files or run commands (`app/adapters/ollama.py`). OpenCode (MIT, `opencode`
CLI, npm `@opencode/cli`) wraps any model, local Ollama included, in a coding
agent loop: read files, edit, run commands, fix, repeat.

Trial, 2026-12-14, in a scratch repo (not the hub): `qwen3.5:9b-16k` via
OpenCode 2.5.1 added `top_words(text, n)` to a Python file, ran the tests and
stopped when they passed. 81 s, 5 steps (read folder, read 2 files, edit,
shell `python run_tests.py`), cost 0. The first model call hit an Ollama
`llama-server` crash (0xc0000409); OpenCode retried and went on by itself.

Still five concepts: OpenCode is one more Agent, i.e. one adapter file plus one
`capabilities.yaml` entry (ARCHITECTURE.md, "A new provider is one new
file"). No stack change: the hub runs `opencode` as a subprocess and never
imports it.

## How it works

- Adapter `app/adapters/opencode.py`, modelled on `gemini.py`:
  `opencode run --format json --auto --archived [--standalone] --model <provider/model>`.
  - `--format json` prints one JSON event per line: `step_start`,
    `tool_use` (tool, input, status), `text`, `step_finish` (reason, tokens
    `{input, output, reasoning, cache: {read, write}}`, `cost`), `retry`
    (error message). Seen in the trial; not documented by OpenCode, so the
    parser is defensive like `gemini.read_events`.
  - `--auto` approves everything not explicitly denied, so the run never
    stops to ask. The deny rules (below) are what keep it in bounds.
  - `--archived` keeps hub runs out of OpenCode's own session lists.
  - `--standalone` (private server for this run) instead of OpenCode's
    background service, which otherwise stays running (~240 MB) after the
    run. To verify in OC0 that the private server exits with the run.
- `read_events(result)`: stdout becomes the joined `text` parts (the last
  one is the report); `tokens_in` = sum of `input + cache.read`,
  `tokens_out` = sum of `output + reasoning`; `retry` messages go to stderr.
  No `step_finish` with reason `stop` → the run failed (exit 1 if the CLI
  said 0), raw stdout kept, like Gemini.
- Model: `model_flag = "--model"`, names are OpenCode's `provider/model`
  (`ollama/qwen3.5:9b-16k`, `ollama/qwen2.5-coder:14b-16k`). Chosen on the
  task form like every agent (`models` in the entry).
- Heavy-job lock: `heavy_job` is `qwen` when the model starts with
  `ollama/`, empty otherwise (a property; the hub already sets `model` on a
  per-run copy). Keeps one heavy local job at a time with ComfyUI/Blender.
- Health (`available()`): `opencode` on PATH, `opencode models` exits 0 and
  lists the entry's `model`, like `ollama.has_model`. For an `ollama/` model
  this also means Ollama is up; the hub still never starts Ollama.
- OpenCode's own config: the hub keeps `config/opencode/opencode.jsonc`
  (deny rules; Ollama `baseURL` only if not the default) and hands it to the
  run with env `OPENCODE_CONFIG=<path>` (OC0: works), never writing into the
  user's project or `~/.config/opencode`. Env for every run:
  `OPENCODE_DISABLE_AUTOUPDATE=1`, `OPENCODE_DISABLE_FREE_MODELS=1` (hides
  OpenCode's hosted `opencode/*-free` models, which would send code out).
  `run_command` already takes `env=`.
- Permissions: top-level `"permissions": [{action, resource, effect}, ...]`
  in that config, last match wins (OC0: deny rules enforced under `--auto`):
  - always deny: `shell` `git push *`, `git reset --hard *`, `rm -rf *`;
    `external_directory` `*`; `webfetch`, `websearch` (a local run stays
    offline).
  - `config/access.yaml` per project: its folders become
    `external_directory` allow rules, its commands `shell` allow rules
    (`access.extend` gets an `opencode` branch); `full_access: true` drops
    the deny list except `git push`.
- Brief: the packer's normal brief and output rules (it can edit, unlike
  `ollama`). Budget small: OpenCode's own system prompt was ~8.6k tokens in
  the trial and the model has a 16k context, so `brief_budget_chars: 10000`.
  A 32k-context Modelfile in `config/ollama/` is the fix if that is too tight.
- Routing: not in `defaults` or `fallback` at first. It runs only when a task
  picks it. Local runs have no quota, so the W1 score would see "unknown"
  (50%); routing to it automatically is a later decision once there is a
  track record.

## Steps

- [x] OC0. Spike (no hub code), 2026-12-14, OpenCode 2.5.1, scratch repo,
      `qwen3.5:9b-16k`. Answers:
      1. Stdin: yes. `echo <brief> | opencode run --standalone --format json`
         with no message argument runs the brief (replied PONG, exit 0). The
         adapter needs no `stdin_args`.
      2. Config: env `OPENCODE_CONFIG=<file>` is read (also
         `OPENCODE_CONFIG_CONTENT=<json>`). Rules go under top-level
         `permissions`. With `--auto`, a `shell` deny (`python *`) and an
         `external_directory` `*` deny were both enforced: the tool call fails
         with "Permission denied: shell" / "…: external_directory", also for
         a compound `cd X && python …`; the run goes on and exits 0. Ollama
         models are auto-discovered without any provider config (an earlier
         miss was a first-start timing issue of the background service).
      3. Processes: with `--standalone` nothing is left after a run (the
         background service otherwise stays, ~240 MB). The hub's own
         `run_command` with a 20 s limit stopped the whole tree: exit 124,
         nothing left running, no stray files.
      4. Exit codes: model not found and Ollama unreachable → exit 1 in ~2 s
         with one JSON line `{"type":"error","error":{"type":
         "provider.no-route","message":"Model unavailable: …"}}`; bad flag →
         exit 1, message on stderr; denied tool → exit 0 (the run continues
         and the model reports the refusal). `opencode models` exits 0 even
         with Ollama down, so `available()` must check that the model is
         listed (as planned).
      Also seen:
      - an `execute` tool that runs JavaScript in a sandbox without
        `child_process`; Qwen tried it to get around the shell deny and failed.
        Leave it on; deny it too if OC5 shows it misused.
      - the `question` tool is cancelled automatically in `run` ("cannot ask
        the user questions"), so a run never hangs waiting for an answer.
      - Run events don't name the model; the adapter always passes
        `--model`, so the run row records it from there.
      - Model load on a cold start: 137 s for a one-word reply.
        `run_timeout_minutes: 20` stays.
      Settled in OC1: `opencode debug config` shows a project's
      `opencode.jsonc` loading after `OPENCODE_CONFIG` (its rules would win);
      with `OPENCODE_DISABLE_PROJECT_CONFIG=1` it is not loaded. The adapter
      sets it on every run. (`~/.config/opencode` still loads first; the
      hub's rules come after it.)
- [x] OC1. Capability entry + config (2026-12-14). Entry also has
      `config: config/opencode/opencode.jsonc` for the adapter to read.
      `opencode debug config` loads all 8 rules from the file. `opencode:` in `capabilities.yaml`
      (`route: cli`, `cost: free`, `model: ollama/qwen3.5:9b-16k`, `models`,
      `brief_budget_chars`, `run_timeout_minutes: 20`, `good_for: [code]`,
      no `usage`). `config/opencode/opencode.jsonc` with the Ollama provider
      and deny rules. Install note: `npm install -g @opencode/cli`.
- [x] OC2. Added the OpenCode adapter with hub config, model health checks, JSON event parsing, Ollama locking and tests.
- [x] OC3. Permissions (2026-12-15). `access.extend("opencode", ...)` adds
      the project's rules as one `--hub-permissions <json>` pair; the
      adapter takes it out and passes `OPENCODE_CONFIG_CONTENT`. Checked
      with the real CLI: that content loads after `OPENCODE_CONFIG` and its
      rules are added after the file's (not replacing them), so a granted
      folder and `python` worked while another outside file stayed denied.
      After the grants the hub file's shell denies follow again, so no grant
      reopens them; `git * push *` added for `git -C x push` (review round
      2; checked with the real CLI: with `git` granted, `git status` ran,
      `git -C . push` and `git reset --hard` were denied). Full access:
      allow-all for the denied actions, then the two push denies.
      main.py unchanged. Tests in `tests/test_access.py`.
- [x] OC4. Run page (2026-12-15), the smallest version: a "Tool calls (N):"
      block in the run's stderr ("Errors and log" on the run page), one line
      per call, paths relative to the project, failures with their error,
      capped at 40. No template change. Real run: 7 calls listed, the
      failed read with its reason.
- [x] OC5. Trial (2026-12-15), through the real adapter (`OpenCode().run`,
      hub env and deny rules; not via the hub UI, which was closed), on a
      throwaway project with `python check.py <task>`, fresh repo per run:

      | Model | text: slugify (1 file) | cart: discount (2 files) | stats: median bug |
      |---|---|---|---|
      | qwen3.5:9b-16k | pass, 157 s, 5 calls | pass, 55 s, 8 calls | pass, 168 s, 8 calls |
      | qwen2.5-coder:14b-16k | fail, 0 calls | fail, 0 calls | fail, 0 calls |

      qwen3.5 never touched check.py; one failed edit (stale oldString) it
      recovered from by reading the file again. qwen2.5-coder wrote its tool
      calls as JSON text in the reply instead of calling tools, so nothing
      changed, yet every run exited 0 with a stop event: the hub would show
      them as succeeded. Decision: default `ollama/qwen3.5:9b-16k`, and
      qwen2.5-coder removed from the `opencode` models list. Follow-up idea
      (not in this plan): treat an agent run that changed no files and made
      no tool calls as suspicious on the run page.
- [x] OC6. Docs (2026-12-15): README (install line, what it's for, its
      fences, health check), ARCHITECTURE.md (adapters list, `config/opencode/`,
      command line, event parsing, tool log, access rules: added in OC1-OC4).
      Settings > Agents and tools lists it with no code change (health is
      the adapter's `available()`).

## Who does what

- OC0: lead, by hand (needs the laptop, short).
- OC2 + its tests: delegate (`ak-delegate codex`, brief: files
  `app/adapters/opencode.py`, `tests/test_adapters.py`, fixture; done when
  `ak-test` passes). OC3: lead (ties into `access.py`).
- Review: `ak-review` after OC2-OC3 and after OC4.
- OC5 summary table: lead; `ak-qwen` may draft the notes.

## Risks

- Small local models are weak at multi-step work. OC5 decides what kind of
  task it gets; until then it only runs when a task picks it.
- The JSON event format is undocumented and may change between OpenCode
  versions: pin the version in the install note, keep the parser tolerant,
  keep raw stdout on any parse failure.
- Ollama's `llama-server` crashed once in the trial; OpenCode retried. If it
  happens often, the run fails with the retry messages in stderr, and the
  hub's own rest/fallback logic applies as for any failed run.
- `--auto` plus `shell` runs with Dan's own user rights. The deny rules and
  the project folder are the only fence; no `full_access` by default.

## Not in this plan

- OpenCode's hosted models (`opencode/*-free`, OpenRouter, etc.): they send
  the project's code to a third party. Separate decision.
- OpenCode as a wrapper for Claude/Codex: they already have adapters.
- `opencode serve` / the HTTP API and SDK: the subprocess route is enough.
- Follow-up runs reusing an OpenCode session (`--session`).
- Usage gauges for OpenCode: local runs cost nothing and have no quota.
