# Build plan, v0.1

- [x] 1. Scaffold: repo layout, venv, FastAPI serving a blank page
       with the Comfy theme
- [x] 2. Settings + database: load config/settings.yaml; SQLite
       schema for projects, tasks, runs, assets; tests
- [x] 3. Projects: load types/*.yaml (game, utility, 3d-print);
       create a project (folders, project.yaml, decisions.md,
       git init + first commit); UI: project list + "New project"
       form
- [x] 4. Asset index: scan a project folder into the assets table;
       show it on the project page with a Rescan button
- [x] 5. Adapters: base.py, claude_code.py, codex.py; available()
       health check shown in the UI header; run() with stdin or
       brief file, tested with a trivial prompt
       - [x] A real reply from each CLI: on the new machine both
             adapters answered a trivial prompt with exit code 0
             (claude 2.1.308, codex-cli 0.166; codex needed
             `--sandbox workspace-write` instead of `--full-auto`).
- [x] 6. Context packer: build the brief within budget; UI shows a
       preview of the brief before sending
- [x] 7. Router: precedence rules + fallback when an agent is
       unavailable; tests
- [x] 8. Tasks + runs: task form; run in the background with htmx
       status polling; git snapshot, diff, commit;
       runs/<id>.md; run log page
- [x] 9. Hackers theme + theme switcher saved to settings
- [x] 10. Walk through every done criterion in SPEC.md, fix the
        gaps, update ARCHITECTURE.md and write a README

## Done criteria, checked on 2026-11-17

Checked against a throwaway hub (temporary database and projects folder)
with the real CLIs: claude 2.1.308 and codex-cli 0.166.

- [x] A new project from the `game` type creates the right folders and
      `project.yaml`: `src`, `assets/models`, `assets/textures`,
      `assets/audio`, `notes`, `runs`, plus one git commit.
- [x] A task sent to Claude Code completes and its run appears in the log
      with the git diff (run 1: created `notes/claude_code.md`, exit code 0).
- [x] The same task sent to Codex works through the same form (run 2:
      created `notes/codex.md`, exit code 0).
- [x] Unplugging one CLI shows it as unavailable and routing falls back:
      with Codex off PATH the header showed `codex: unavailable`, and a task
      asking for Codex ran on Claude Code with the reason recorded.
- [x] Switching to the Hackers theme changes the whole UI with no reload
      errors (checked in a browser on the home and project pages; no
      console errors).
- [x] `ARCHITECTURE.md` matches the code (layout, tables and sections
      compared with the repo; four stale lines corrected).

Known gaps, left for Dan to decide:

- Decision 7 says the UI can edit the settings; only the theme can be. The
  projects folder and database path are edited in `config/settings.yaml`.
- `CLAUDE.md` refers to `SPEC.md`, but the file is named
  `Agent Hub — v0.1 Spec.md`.

# Build plan, v0.3 (draft, written 2026-11-26)

Started 2026-11-26 (Dan: "let's begin building the gemini integration").
Same working style as v0.1: one step at a time, tests after each step, stop
for review. Grok moved to the very end of all production (Dan, 2026-11-26):
no paid-per-token work until the hub is ready to share publicly.

Order: the free, subscription-backed agent first, then the hub's own tool
runner, then each tool on top of it. Every tool is one adapter file plus one
`capabilities.yaml` entry, and is deletable on its own.

- [x] 1. Gemini adapter: `adapters/gemini.py`, an entry in
       `capabilities.yaml`, tests in `test_adapters.py`
       - [x] Quota: Dan's AI Pro plan, signed in with Google. The old
             `gemini` CLI (0.66) is refused for individual accounts, so
             the adapter runs the Antigravity CLI `agy` (1.5.18) instead
       - [x] Usage gauge: real quota from `agy -p /usage` (no tokens
             spent), re-asked at most every 5 minutes. Token counts per
             run come from its output
       - [x] Routing: last in the fallback, after Claude Code and Codex
- [x] 2. Tool runs (the foundation for steps 3-7): the router can send a
       task to a tool the hub runs with no agent (`can_drive: [hub]`).
       A tool run is still a Run (command, output, files made, duration,
       exit code, `runs/<id>.md`), so no sixth concept. Decide with Dan:
       tool adapters live in `adapters/` beside the agents, or in a
       `tools/` folder with the same `available()` / `run()` shape.
       Update `ARCHITECTURE.md` in the same change.
       - [x] Dan chose `app/tools/` (2026-11-26). Same `available()` /
             `run()` shape; parameters are `name=value` lines in the task
             description; no fallback from a tool to an agent. No real
             tool yet: tested with a stand-in that runs Python
- [x] 3. OpenSCAD: render `scad/*.scad` to `stl/` and a preview PNG,
       with `-D name=value` parameter overrides from the task form, so a
       dimension change costs zero tokens. Test with a tiny `.scad`.
       - [x] OpenSCAD Nightly (2026.11.26), path in `capabilities.yaml`.
             Neither it nor 2021.01 can export PNG on this laptop (no
             OpenGL offscreen view), so the hub draws the preview from the
             STL in plain Python (Dan's choice, 2026-11-26)
       - [x] Checked end to end on a throwaway hub: `width=50` and
             `hole=5` on a bracket gave `stl/bracket.stl` and
             `stl/bracket.png` in one run commit, no agent
- [x] 4. Slicer: `stl/*.stl` to `gcode/` with a profile from `config/`.
       - [x] Decided (Dan, 2026-11-26): Creality Print 7.3, already
             installed, instead of PrusaSlicer or OrcaSlicer. Its headless
             mode is the hidden `--cli` switch (plus `--need-gcode-file`).
             Presets are Creality Print's own, by name, set in
             `capabilities.yaml`; the `3d-print` type now names
             `creality_print` (no `config/creality.ini`)
       - [x] Dan's own presets work: the hub merges them onto their parent,
             because the CLI can't read them as saved
       - [x] Checked end to end on a throwaway hub: OpenSCAD, then a slice
             with "Quality Trees - Matte PLA" and "Soleyin Grey PLA" gave
             `gcode/bracket.gcode` (tree supports, about 8 min)
       - [x] Run logs no longer carry the text of STL or G-code files in
             their diff (`config/gitattributes`): 425 KB to 4 KB per run
- [x] 5. 3D-print pipeline: one button on a `3d-print` project runs the
       type's `pipeline` (OpenSCAD, then slicer) as tool runs, stopping
       at the first failure
       - [x] One parameter box per step; each step is its own task and run,
             following the one before. `printer` shows as "not built yet"
             and is skipped until step 6
       - [x] Checked end to end on a throwaway hub: `width=60`, `hole=5`,
             then Trees + Soleyin presets gave the STL, preview PNG and
             G-code in two run commits from one button press
- [x] 6. Printer (Creality K1 SE via Moonraker, port 7125): show state,
       temperatures and progress; upload G-code; never start a print
       automatically; log each print to `runs/` with the settings used.
       Printer address goes in `config/`.
       - [x] Built ahead of the printer (Dan, 2026-11-26) and tested
             against a stand-in Moonraker: upload with `print=false` only,
             slicer settings in the run log, status panel, the pipeline
             skips it while the printer is off
       - [ ] Real check: once Dan roots the K1 SE and installs Moonraker
             (Guilouz helper script), set `url` under `printer` in
             `capabilities.yaml` and upload one G-code
- [x] 7. Blender: run `blender --background --python <script>` as a tool
       run (scene info, preview PNG, GLB export), output into the
       project's `assets/`
       - [x] Blender 5.2.3 LTS, path in `capabilities.yaml`. One hub script
             (`app/tools/scripts/blender_hub.py`) does `do=info,preview,glb`:
             scene info in the log, `assets/previews/<name>.png` (Workbench,
             headless on the GPU), `assets/models/<name>.glb`
       - [x] Checked end to end on a throwaway hub: a `game` project's
             `.blend` gave info, preview and GLB in one run, all indexed
- [x] 8. ComfyUI: queue an API-format workflow JSON on
       `localhost:8188`, poll for the result, save images to `assets/`
       with a sidecar `.json` (workflow, prompt, seed)
       - [x] HTTP with urllib; the hub never starts ComfyUI (unavailable
             while it's down). Parameters: prompt, workflow, seed, count,
             out. Prompt and seed go where `ak-comfy` puts them
       - [x] Checked end to end on a throwaway hub with ComfyUI 0.42.1
             (started by `ak-comfy`): two 1024x1024 textures with
             z-image-turbo, seeds 11 and 12, in 44 s, saved to
             `assets/textures/` with sidecars and indexed
       - [x] Known gap closed (2026-11-27): ComfyUI, Blender and Ollama
             runs take agent-kit's one-heavy-job lock (`app/heavy_lock.py`)
- [x] 9. MCP config for agents: the hub writes (never proxies) the MCP
       entries that let Claude Code / Codex / Gemini drive Blender,
       OpenSCAD and ComfyUI themselves (blender-mcp, openscad-mcp,
       comfyui-mcp-server). Opt-in per project; blender-mcp can run
       arbitrary code, so local only and off by default.
       - [x] Decided (Dan, 2026-11-26): the hub's own small MCP server
             (`app/mcp_server.py`) offering the hub's tools, instead of the
             third-party servers (not installed, need uv, and blender-mcp
             needs Blender's window open). Agent tools panel per project,
             off by default; writes the `agent-hub` entry in `.mcp.json`
       - [x] Checked with the real CLIs: `claude -p` (haiku) and
             `codex exec` each called `openscad` through the server and
             reported exit code 0; the call was logged in
             `runs/tool-calls.md`
       - [x] Gemini (2026-11-27): agy loads a workspace plugin, so Agent
             tools also writes `.agents/plugins/agent-hub/`, and Gemini runs
             allow `mcp(agent-hub_agent-hub/*)`. Checked with agy 1.5.18: a
             Gemini run rendered the bracket at `width=48` through the hub's
             server (exit code 0, logged in `runs/tool-calls.md`)
- [x] 10. Walk through v0.3 done criteria (to be written with Dan before
        step 1), update `ARCHITECTURE.md` and the README
        - [x] Criteria drafted from the steps above (Dan asked to finish
              v0.3 on 2026-11-26) and walked through below; README has a
              Tools section

## v0.3 done criteria, checked on 2026-11-26

Checked on a throwaway hub (temporary database and projects folder) with
the real programs: OpenSCAD Nightly, Creality Print 7.3, ComfyUI 0.42.1,
claude 2.1.308, agy 1.5.18. Blender 5.2.3 and Codex were checked in steps 7
and 9.

- [x] The header shows each tool's health: blender, comfyui,
      creality_print and openscad available; printer unavailable (no
      address yet).
- [x] A `3d-print` project shows the Pipeline, Printer and Agent tools
      panels; the Printer panel says to set the printer's address.
- [x] One press of Run pipeline with `width=50` gave `stl/bracket.stl`,
      `stl/bracket.png` and `gcode/bracket.gcode` in two tool runs (exit
      code 0 each); the printer step was skipped, not a failure.
- [x] With Agent tools on, a Claude Code task (haiku) changed the `.scad`
      default to 45 mm and rendered it itself through the hub's MCP server:
      run exit code 0, the call logged in `runs/tool-calls.md`. (Codex did
      the same in step 9.)
- [x] A `comfyui` tool run on a `game` project made
      `assets/textures/short_green_grass_ground_texture_top_3.png` with its
      sidecar.
- [x] A Blender tool run gives info, preview and GLB (step 7).
- [x] A Gemini task: "Create notes/gemini.md containing one line: the
      bracket's default width". First it made no file: agy tried a
      terminal command, which headless mode denies without asking, and
      still exited 0. Fixed: such a run is now recorded as failed, and
      (Dan, 2026-11-26) Gemini runs allow terminal commands inside agy's
      sandbox (`command(*)` through `--settings`, this run only). Rerun:
      exit code 0, `notes/gemini.md` says 40 mm. The sandbox refused a
      write to the home folder (a temp folder was allowed).
- [x] `ARCHITECTURE.md` describes Agent tools (MCP) and the printer; the
      README has a Tools section.

Known gaps, left for Dan to decide:

- The printer has only been tested against a stand-in Moonraker.
- ~~Gemini runs don't get Agent tools.~~ Closed 2026-11-27 (an agy
  workspace plugin per project).
- ~~Hub tool runs don't take agent-kit's one-heavy-job lock.~~ Closed
  2026-11-27 (`app/heavy_lock.py`).

## After v0.3

- Later items from the spec: local AI installer wizard, MCP server,
  theme sharing
- **Last, before going public:** Grok adapter (xAI API, paid per token).
  Only once Dan decides to spend on it; the browser fallback in the spec
  stays out (official APIs and CLIs only, rule 7).
