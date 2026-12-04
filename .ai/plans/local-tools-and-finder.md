# Plan: Digital Dan as hub tools, config-defined tools, and finding missing tools

Draft by Claude Code, 2026-12-03, for Dan's review. Nothing built yet.
Code lane lead is Codex (`ak-lead`); this plan is the brief.

## Why

Two things cost tokens today that shouldn't:

1. **Every Digital Dan video is a new script written by an agent.** The voice
   (`voice.py`, Chatterbox) and puppet (`puppet.py`, v5 SVG + Sharp) are
   stable, but each post has its own ~400-line `render_<slug>.py`, and they
   chain through `importlib` across post folders (`render_jack.py` loads
   `2026-11-20-almost-almost/render_inbox.py`, which loads
   `2026-10-29-format-comparison/render_comparison.py`, which loads
   `2026-10-28/build_sketch.py`). An agent re-learns that chain every time,
   and editing an old post can break a new one.
2. **The hub can't tell when a task needs a tool it doesn't have.** A video
   or audio request goes to a paid agent, which can't make one, and that only
   shows up after the tokens are spent.

## What we're building

- **Part R: tools defined in config.** A new hub tool type lets a tool be a
  config entry instead of a Python file. Digital Dan and any tool installed
  later (Part G) use it.
- **Part D: Digital Dan as two hub tools.** `dan_voice` and `dan_video` run
  with zero tokens. Plans and agents (over MCP) call them instead of writing
  render scripts.
- **Part G: find and install missing tools.** When a step needs something no
  worker can do, the hub looks for a free tool in a curated catalog. It
  installs one only after Dan approves. If nothing free fits, the step fails
  and the hub recommends the best paid service.

Still five concepts. A recipe is a Tool, an install is a tool Run, and a
catalog entry is config.

## Part R: config-defined tools ("recipes")

**R1. `app/tools/recipe.py` and `config/recipes.yaml`.** Each entry becomes
one Tool, found by `load_tools()` like the Python tools:

```yaml
dan_voice:
  about: Digital Dan's voice. One WAV per line of a script.yaml, local Chatterbox.   # the help text Qwen, the planner and MCP see
  executable: C:/AI/AppsByDanAvatar/venv-voice312/Scripts/python.exe
  args: ["{project}/tools/local_avatar/dan_voice.py", --script, "{script}", --out, "{out}",
         --seed, "{seed}", --device, "{device}", [--lines, "{lines}"]]   # [...] is left out when empty
  params:                       # the only names accepted; anything else is ParamError
    script: {file: [.yaml], required: true}
    out:    {folder: true, default: "{script_dir}/voice"}
    seed:   {int: [0, 2147483647], default: 7}
    device: {choice: [cuda, cpu], default: cuda}
    lines:  {text: true}                                  # redo only these line ids
  heavy_job: voice              # the shared GPU lock (agent-kit's "voice" name)
  run_timeout_minutes: 20
  can_drive: [hub, claude_code, codex, gemini]
```

(Built 2026-12-03. Changed from the draft: no `projects:` field; which
projects see a tool is the project type's `tools:` list, as for the other
tools.)

- Arguments are lists. `{name}` is replaced only inside list items, never
  joined into a shell string. File and folder params go through the same
  inside-the-project check as `source_files()`.
- `capabilities.yaml` keeps health and limits; `recipes.yaml` holds the
  command shape. A recipe with no `capabilities.yaml` entry gets the
  defaults (`check` = the executable exists).
- Safety: a recipe runs one fixed program with checked params, like
  OpenSCAD. A recipe whose `script` sits inside the project is code the
  project can change, so it is offered over MCP only when `can_drive` names
  the agent. That matches `blender_script`'s rule; Dan picks per recipe.
- Tests: param checking, `{}` substitution, path escape refused, a missing
  executable is unavailable, and deleting `recipes.yaml` changes nothing
  else.
- Update ARCHITECTURE.md ("Tool runs" → "Recipes") in the same change.

## Part D: Digital Dan tools

**D1. One stable renderer, in the Social Media Manager project** (project
work, done as a hub task in that project, not in the hub repo):

- `tools/local_avatar/dan_voice.py`: reads `script.yaml`, calls the
  existing `voice.py` code per line, writes `voice/line-<id>.wav`, then
  checks each take with faster-whisper tiny on the CPU and writes
  `voice/check.md` (expected text vs heard). This is the step teaser 1
  skipped ("takes not transcribed").
- `tools/local_avatar/dan_video.py`: reads the same `script.yaml` and the
  takes, and writes `<name>.mp4`, `captions.srt`, `cover.jpg` and
  `contact.jpg`. It is the common core of `render_inbox` / `render_jack`
  moved into one module: puppet v5, mouth-pose hold, deadpan eyes, silence
  gating, music bed with duck/lift, labels, title card and cut-aways to
  images the script names.
- Format:

  ```yaml
  name: digital-dan-mediocrity-jack
  size: 1080x1920
  music: {file: ../../assets/audio/porch-light-glow.mp3, start: 12.0}
  lines:
    - {id: "1", text: "Jack of all trades, master of none.", pause: 0.5, label: JACK OF ALL TRADES}
    - {id: "2", text: "Yeah. That's me.", deadpan: true}
    - {id: "6b", text: "It's called Mediocrity.", scene: {image: title.png}}
  tail: 1.9
  ```

- Anything a post needs beyond this (custom props, the scale gag) stays a
  per-post script. It imports `dan_video`, not another post's file.
- Done when: re-rendering teaser 1 from a `script.yaml` matches the
  approved video's timing (same takes in, same cut points out). Old posts
  keep their own scripts; no rewrite of history.

*Built 2026-12-03* (Social Media Manager, merged into
`codex/digital-dan-dec-02-trend-scripts` as 8063a60; Codex reviewed twice).
Changed from the draft, and what D2 must know:
- Files: `dan_script.py` (the format), `dan_voice.py`, `dan_check.py`
  (runs in `C:/AI/AppsByDanAvatar/bootstrap/Scripts/python.exe`, the only
  Python with faster-whisper), `dan_video.py`, `gpu_lock.py`,
  `render_svgs.cjs`. Run with `venv-voice312` (`venv-voice` is broken: its
  base Python is gone).
- Takes go to `C:/AI/AppsByDanAvatar/output/<name>/voices`, never the repo.
- `dan_voice` defaults to the CPU; `--device cuda` takes agent-kit's GPU
  lock itself. So the `dan_voice` recipe sets no `heavy_job` (the hub
  would hold the lock and the script would wait on it), or passes
  `--no-lock` with `heavy_job: voice`. Prefer the latter: the hub's lock
  also frees Ollama and ComfyUI first.
- Renders are `<name>.mp4`, `<name>.srt`, `<name>-cover.jpg`,
  `<name>-contact.jpg`, refused if present without `--overwrite`. The
  recipe needs an `overwrite` choice param (hub runs are committed, so it
  can default to yes).
- Teaser 1's `script.yaml` gives `render_jack.py`'s exact cuts and length
  from the same takes (test and a real render). Its voice check flagged
  line 4: heard "that's something like a problem".
- Gaps: the project's `TEST_CMD` now uses the voice Python (254 -> 260
  tests, all pass; plain `python` couldn't import numpy).

**D2. Register them.** Add `dan_voice` and `dan_video` recipes, then:

- `types/social.yaml` `tools:` gets both.
- `planner.yaml` rules under `social`: `digital dan`, `dan video`,
  `talking head` → `dan_video`; `voice lines`, `dan voice` → `dan_voice`.
- The planner brief gets the recipe: script (agent, cheap) → `dan_voice` →
  check takes → `dan_video` → captions (Qwen) → post.yaml (agent) → Dan
  approves.
- Done when: a plan for "make a Digital Dan teaser saying X" has two
  zero-token tool steps, and only the script and captions use a model.

Built 2026-12-03 (commit below). Changes from the draft: `render the video`
and `record the lines` were left out of the rules (too broad: they'd catch
non-Dan videos). The brief has no post.yaml step: nothing is scheduled in a
plan, Dan approves the files first. `dan_voice` passes `--no-lock` (the hub
holds the GPU lock as `heavy_job: voice`); `dan_video` passes `--overwrite`
(its outputs are named after the script, so it never replaces a post's
other files). Verified by a real hub-recipe run: voice 138 s on CPU, video
18 s, 24.48 s teaser, 0 tokens.

**D3. Zero-token nudge on single tasks.** On the task form, with the agent
set to `auto`, run `suggest_worker()` (already pure) over the title and
description. On a match, show "This looks like a `dan_video` job: run it as
a tool (no tokens) / make a plan". Suggest only, nothing switches by itself.
Test: matching words show the hint; an explicit agent never does.

Built 2026-12-03: the hint appears on Preview brief (the form has no live
check as you type), only for tools the project may run that are up.

## Part G: missing tools, free first, paid as advice

**G1. The planner can say "nothing here can do this."** A step may carry
`needs: <capability>` (e.g. `video_generation`, `speech`, `music`) instead
of a worker. The planner brief lists what agents can't do (no audio, video
or images on their own). `check_plan()` gets a new verdict, `needs tool`.
Like `blocked`, it is never moved to an agent silently, and the plan can't
run that step until it is resolved. Test: a `needs` step with no matching
worker gets the verdict; one with a matching worker gets that worker.

Built 2026-12-03: the capability names and their tools live in
`config/planner.yaml` `capabilities:` (G2's catalog adds what can be installed
for each). The worker of an unresolved step is `none`; a worker picked by hand
wins over `needs`.

**G2. The catalog: `config/tool_catalog.yaml`.** Curated, in git, edited by
people (or proposed by G4, then reviewed). Per capability, free options in
order, then paid ones:

```yaml
video_generation:
  free:
    - id: ltx-video-2b
      what: Text/image to short video clips in ComfyUI
      install: {method: comfy_models, files: [{url: ..., sha256: ..., size_gb: ...}], workflow: ltx-video}
      needs: {vram_gb: 8, disk_gb: 12}
      licence: ...
      becomes: comfyui workflow=ltx-video      # how the hub uses it afterwards
  paid:
    - id: sora-api
      what: OpenAI video model
      cost: per second of video
      integration: API key in config/, an HTTP tool like comfyui.py, a confirm before each run
```

The versions, sizes and hashes above are placeholders, filled in and checked
when each entry is added. `app/toolfinder.py` (pure) does three things:

- `options(capability)` returns the catalog list.
- `fits(option, machine)` checks VRAM, RAM and free disk. `machine` comes
  from `nvidia-smi --query-gpu=memory.total` and `shutil.disk_usage`, read
  once and cached.
- `resolve(step)` returns one of: already installed (use it), free fit
  (offer install), free but doesn't fit this machine (say why), or none.

Tests with a fake catalog and fake machines.

Built 2026-12-03. Changes from the draft: `resolve(capability, ...)` takes a
capability, not a step, and its answer is added to the step's note by the
plan checker. Settings are `tool_install:` in `config/settings.yaml`
(`comfyui_models`, `tools_root`, `min_free_gb`). Three free entries, each
`checked: false` with no sha256 yet: wan21-t2v-1.3b (video), ace-step-v1
(music), stable-audio-open-1.0 (sound effects, non-Apache licence). Before
G3 installs any of them: check each url, size, licence and hash on the
model's own page and set `checked: true`. "Installed" means every file is in
place; G3 also needs the `becomes` workflow file.

**G3. Install: automatic under a limit (Dan, 2026-12-03).** When a plan
is checked, a `needs tool` step whose best free fit passes every rule below
is installed automatically, before the step runs. Anything else shows
**Install <name> (free, <size> GB, <licence>)** on the plan page and waits
for Dan's click, with the reason it wasn't automatic ("12 GB, over the 10 GB
limit"). Both paths run the same `installer` tool: a hub-only Run, logged and
committed like any run.

Automatic only when all of these hold (`config/settings.yaml`):

```yaml
auto_install:
  enabled: true
  max_gb: 10              # the download, all files together
  min_free_gb: 30         # disk left afterwards, on the target drive
  methods: [ollama_pull, comfy_models, venv_pip]   # winget needs an agreement: always a click
  per_day_gb: 25          # all automatic installs in 24 h together
```

- The entry is in the reviewed catalog (`tool_catalog.yaml`, in git) with a
  `sha256` for every file. Proposals from G4 are never installed
  automatically, even after they're accepted, until a person has set
  `auto: true` on the entry.
- The licence is in an allow-list in the catalog's header (e.g. MIT,
  Apache-2.0, a model licence Dan has read once). Non-commercial or
  unknown licences always need the click, since the videos are for posts.
- It fits the machine (`fits()`), and no other install is running.
- A plan step shows "will install <name> (<size> GB) first" in its cost
  column before Approve, so an automatic install is never a surprise. Each
  one is a line in the hub's Recent runs and in `notes/installs.md`, with
  Uninstall (delete the folder or files it wrote, from its run's list).

The installer uses fixed methods only:

| method | does |
|---|---|
| `winget` | `winget install --id <id> --exact --accept-package-agreements` (shows the agreement in the button first) |
| `ollama_pull` | `ollama pull <model>` |
| `comfy_models` | download each file into ComfyUI's model folder, check `sha256`, then copy the workflow into `~/agent-kit/workflows` |
| `venv_pip` | create `<tools_root>/<id>/venv`, `pip install` pinned versions from the catalog |
| `git_pinned` | clone at the catalog's commit into `<tools_root>/<id>` |

- Never `curl | sh`, never a URL that isn't in the catalog, never a hash
  mismatch (the file is deleted and the run fails).
- `tools_root` lives in `config/settings.yaml` (default `C:/AI/hub-tools`).
- After installing, the catalog's `becomes` is written (a recipe entry or
  a ComfyUI workflow), the hub rechecks health, and the step's verdict
  turns `ok`.
- Takes the heavy-job lock for model downloads that touch ComfyUI's
  folders.

Built 2026-12-03 (part): the installer (`comfy_models` only; the other
methods refuse with "doesn't do yet" until a catalog entry needs one), the
Install button with "not automatic" reasons, and the auto rules, shipped with
`enabled: false`. The licence allow-list is in `settings.yaml`
`auto_install.licences` (Dan: MIT, Apache-2.0), not the catalog header, so
the catalog stays one list per capability. Left for after G7: starting an
eligible install by itself before its step runs, and "will install X first"
in the cost column. Also left: writing `becomes` (the workflow file) and
routing an installed option to its worker; every current entry is
`not_ready` until G6. The installer does not take the GPU lock: downloads
use no GPU and files appear only when complete (`.partial`, then a rename).

**G3b. Automatic installs (Dan, 2026-12-03, after G7).** Build split:
1. `toolfinder.becomes_of(option)`: the worker and parameters an installed
   option `becomes` (`comfyui workflow=wan21-t2v` -> comfyui,
   `workflow=wan21-t2v`). The plan checker turns a `needs` step whose option
   is installed and ready (not `not_ready`, workflow found, worker up) into
   a normal step for that worker, with those parameters before its input.
2. A `needs` step whose free option fits and passes every `auto_install`
   rule (and the installer is up) gets `install: <id>`: it can be approved,
   the cost column says "will install <id> first (N GB, free), then no
   tokens", and the plan page says it installs by itself.
3. Running it: the step's first run is the installer (its own run, title
   "... install <id>"); the rules are checked again then (the day's limit
   may have filled). Then the step is checked again and runs as its
   worker. A failed install fails the step; an install that still leaves
   the step without a worker fails it with why. One install try per run of
   the plan.
4. Tests with a fake ready catalog entry and the rules turned on; the real
   config stays `enabled: false`, and every real entry is still unchecked
   and `not_ready`, so nothing changes for Dan until G6 and a person checks
   an entry.

Built 2026-12-03 as planned. Difference: the cost column says "will install
<id> first (free), then no tokens" (the size is in the step's note).

**G4. Not in the catalog: an agent researches, Dan reviews.** If `resolve()`
finds nothing, the step offers **Look for a free tool (uses tokens)**. A
cheap agent with web search gets the capability, the machine limits and the
catalog format. It returns at most 3 candidate entries, each with source
URL, licence, size and hash. They go to `notes/tool-proposals.md`, not into
the catalog. Dan adds one by hand (or with an Accept button that writes the
entry and shows it in the diff). Nothing found and installed in one go.

**G4 build split (Dan said "start G4", 2026-12-04).**
- A. Codex (`ak-delegate codex`): `app/proposals.py` (pure) and
  `tests/test_proposals.py`: `extract()` takes candidate entries from
  fenced yaml blocks in an agent's reply (at most 3); `check()` lists what's
  wrong with one (id format, id already in the catalog, https source and
  urls, relative `to`, size, 64-hex sha256, licence, known method);
  `clean()` keeps known keys only and sets `checked: false`;
  `append_notes()`/`read_notes()` for `notes/tool-proposals.md` (markdown
  for people, a marker comment and a yaml block per candidate);
  `accept()` adds an entry to `config/tool_catalog_accepted.yaml`.
  `toolfinder.load_catalog()` merges that file after the reviewed catalog
  (reviewed ids win).
- B. Claude (lead): the research run and the plan page. Settings
  `tool_research: {agent: claude_code, model: sonnet}`. The run is Claude
  Code with `--permission-mode default --allowedTools WebSearch WebFetch`
  (no file edits, no shell), a brief with the capability, the machine's
  limits, the allowed licences, the catalog format and the ids to avoid.
  Route `POST .../plans/<plan>/research/<step>` (htmx only) on a pending
  `needs tool` step with no free option that fits; after the run the hub
  parses the reply and writes the notes. The plan page lists that
  capability's proposals with their problems, or **Accept** (htmx only,
  checked again), which writes the entry and rechecks the plan, so the G3
  Install button appears. Accepted entries are `checked: false`: never
  installed by themselves until a person checks them.

Built 2026-12-04 as split: A by Codex (merged without its `.agent.env`),
B by Claude. The research run's model is `tool_research.model` (sonnet).

**G5. No free way: fail with advice.** When `resolve()` says none, nothing
fits, or Dan declines, the step fails with `needs paid service`. The run note
lists the catalog's paid options (what it costs, what the integration takes)
and recommends one, using the order in the catalog. The rest of the plan
carries on; steps waiting on it hold. Nothing is signed up for or keyed in
automatically; adding a paid service is its own build step later.

**G5 build split (Dan said "start G5", 2026-12-04).** Claude (lead) builds
it all: the pure part is one short function (`toolfinder.paid_advice()`),
too small to brief separately; the rest ties the checker, the approval
gate, the plan runner and the page together.
- `toolfinder.paid_advice(capability, found)`: "needs paid service: <why no
  free way>. Paid options: <id> (<what>; <cost>; takes <integration>), ...
  Recommended: <first paid> (first in the catalog). Nothing was signed up
  for or keyed in." With no paid options it says so and points to the
  catalog or an agent.
- The checker marks a `needs tool` step `no_free` when `resolve()` gives
  `none` or `free, doesn't fit`. Approval no longer blocks on it (nor on a
  step whose capability Dan declined): it blocks only on a free option that
  fits and isn't installed by itself, or an installed one that isn't ready.
- Decline: a free fit's **Go on without it** (draft, htmx only) adds the
  capability to the plan's `declined` list (kept through rechecks);
  **Undo** removes it. A declined capability is never installed by itself.
- Running: the step is checked again (an installed tool still wins; a free
  fit may install itself unless declined). With no free way, or declined,
  the step fails with the advice as its note (no run, no tokens); steps
  not waiting on it carry on, those waiting hold, the plan ends in
  "needs attention" as with any failed step.
- The cost column says "no free tool: fails with paid-service advice (no
  tokens)".
- Difference from the draft: the advice is the step's note, not a run
  note, since no run starts.

Built 2026-12-04 as split.

**G6. First real entry: local video.** One free video model that fits an
8 GB laptop GPU through ComfyUI, picked by testing two candidates on this
machine (clip length, time per clip, quality vs Digital Dan's use). Plus the
paid entries for `video_generation` and `talking_avatar`. Done when a plan
"make a 5-second clip of X" goes `needs tool` → Install → runs, with no agent
tokens past the plan.

Built 2026-12-04 (code lane, `feat/comfy-video`: the repo changes are code
and config; the models live in ComfyUI's folder, outside git).
- The ComfyUI tool saves each output with the extension ComfyUI gave it
  (.mp4 from SaveVideo), and reads `config/workflows/` (the hub's own,
  `wan21-t2v` and `wan22-ti2v`). A `needs` step the planner wrote in words
  becomes the tool's `prompt=` when an installed option takes it.
- ComfyUI's time limit is now 30 minutes per image or clip.
- Tested on the RTX 3070 Laptop (8 GB), same fox prompt, both installed by
  the hub's installer (hashes matched):
  | | Wan 2.1 T2V 1.3B | Wan 2.2 TI2V 5B |
  |---|---|---|
  | download | 9.8 GB (fits the 10 GB automatic limit) | +11.4 GB (18.1 GB alone: always a click) |
  | clip | 5.06 s, 832x480, 16 fps | 5.04 s, 832x480, 24 fps |
  | time per clip | 11.3 min warm (11.4 cold) | 4.8 min |
  | look | good colour and light, soft; the fox turns round near the end | smoother run, one direction; washed out, pink cast |
  Wan 2.1 stays the first free option (it fits the automatic rules); Wan 2.2
  is listed second. Dan picks after watching both clips.
- Done-test passed: plan #251 in Test, "make a 5-second clip of a fox",
  went needs tool -> Install (run #252) -> rechecked onto comfyui -> run #256
  saved the .mp4; no agent tokens past the plan. (The first try, run #253,
  hit the old 10-minute limit.)
- Paid entries: video_generation already had two; `avatar_video` (the
  planner's name for talking-avatar videos, Digital Dan's dan_video) got
  HeyGen and D-ID as advice.

**G7. Installed tools and disk: scan, judge, clean up.** A **Tools & disk**
panel on the Settings page, plus a short line in the header when free disk
drops under `min_free_gb`.

- **Scan** (`app/inventory.py`, on demand and once a day; read-only, no
  tokens). It finds what's installed and how big it is:
  - hub installs: `notes/installs.md` and each install run's file list;
  - Ollama: `ollama list` (name, size);
  - ComfyUI: the model folders, with files matched to the workflows in
    `~/agent-kit/workflows` and projects' `workflows/` that load them;
  - `tools_root` folders, and the paths named in `recipes.yaml` and
    `capabilities.yaml` (e.g. the Digital Dan venvs and models).
  Sizes come from walking each folder once; results are cached in
  `data/inventory.json` with the scan time.
- **Last used**, from records the hub already keeps: tool runs in the
  database, MCP calls in each project's `runs/tool-calls.md`, ComfyUI
  sidecars (`model` field), and Ollama models picked by runs. Plus who
  depends on it: a recipe, a project type's `tools:`, a workflow, the
  catalog's `becomes`.
- **Verdict per item** (pure, tested):
  - `keep`: used in the last `keep_days` (default 30), or something still
    depends on it;
  - `unused`: nothing depends on it and not used for `keep_days`;
  - `superseded`: the catalog marks a newer entry for the same
    capability, and that one is installed;
  - `orphan`: files in `tools_root` or ComfyUI's folders that no install,
    workflow or catalog entry explains;
  - `unknown use`: installed outside the hub with no usage record. The
    hub can't tell, so it never calls these unused.
  Each row shows the size, the last use, what depends on it and, for
  catalog items, "free to reinstall: N GB, automatic" so removing it is
  clearly cheap to undo.
- **Cleanup is a click, never automatic.** Remove on a hub-installed item
  deletes exactly the files its install run recorded (or `ollama rm`), as
  an `installer` Run with `action=remove`, after a confirm that names the
  files and size. Items installed outside the hub (the Digital Dan venvs,
  ComfyUI models installed by hand) are listed with their path, but the
  hub doesn't delete them; the row says where they are. Nothing is ever
  removed while a run or plan that uses it is active.
- **When disk gets tight.** If an automatic install would leave less than
  `min_free_gb`, it doesn't install. The step says "needs 9 GB; removing
  these unused tools would free 14 GB" and links the panel.
- Settings: `inventory: {keep_days: 30, scan_hours: 24}`.
- Tests: verdicts from fake inventories and usage records; Remove only
  touches the recorded files; a running tool can't be removed.

Build split (2026-12-03, Claude leads; Codex reviews, so no delegation:
Codex's quota is for review and Gemini routine is off):
1. `app/inventory.py`: `scan()` (hub installs from `installs.jsonl`,
   ComfyUI model files, `ollama list`, `tools_root` folders, recipe
   folders), `usage()` (runs table, ComfyUI sidecars, `runs/tool-calls.md`),
   `depends()` (workflows naming a file, recipes, types' `tools:`, the
   catalog's `becomes`), and pure `judge()`. Cache `data/inventory.json`.
   Catalog gets an optional `replaces: [ids]` for `superseded`.
2. Install journal records the project folder, so Remove can run as an
   installer run of the project that installed it (older entries: the row
   gives the command line instead).
3. Settings tab **Tools & disk**: free disk, last scan, Scan now, the
   table, Remove (htmx only, confirm names files and size, refused while a
   ComfyUI or installer run is active or a plan is running).
4. Header line when free disk is under `min_free_gb`; a plan step's "doesn't
   fit" note adds what removing unused items would free.

Built 2026-12-03: all four. Differences from the plan above: hub tools whose
Python builds a ComfyUI graph (model3d) count as dependents of the model
files they name; Ollama models aren't removable (the hub never installs
them); auto-install stays `enabled: false` until Dan turns it on.

## Order and lanes

| Step | Who | Size |
|---|---|---|
| R1 recipes | Codex (lead) | ~3 files + tests |
| D1 stable renderer | hub task in Social Media Manager (claude_code) | project-side |
| D2 register + rules | Codex | config + planner brief |
| D3 single-task nudge | delegate (`ak-delegate claude`) | 2 files |
| G1 `needs` verdict | Codex | planner.py + tests |
| G2 catalog + finder | delegate | pure module + tests |
| G3 installer | Codex, `ak-escalate` design review first (it downloads and runs things) | |
| G4 research proposals | later, after G3 is used for real | |
| G5 paid advice | with G2/G3 | |
| G6 local video | asset lane (`asset/local-video`, Claude) | |
| G7 inventory + cleanup | delegate the scan and verdicts (pure); Codex the panel and Remove | before auto-install goes on |

Every step: `ak-test`, `ak-review`, stop for Dan.

## Decisions for Dan

1. ~~Install approval~~ Decided (Dan, 2026-12-03): automatic under a limit,
   catalog entries only (G3). Limits confirmed the same day: 10 GB per
   install, 25 GB a day, 30 GB left free. Still open: the licence
   allow-list. Dan also asked for a way to scan installed tools and judge
   whether each is worth its disk space (G7).
2. **Where the Dan renderer lives.** Recommended: the Social Media Manager
   project (`tools/local_avatar/`), under git with its tests. Alternative:
   `C:/AI/AppsByDanAvatar` (outside git; models and private audio stay
   there either way).
3. **G4 web research.** Build it now, or keep the catalog hand-curated
   until it proves too small.
4. **Spec scope.** G3 is most of the spec's "local AI installer wizard"
   (a "later" item). This plan starts it now. Confirm.
