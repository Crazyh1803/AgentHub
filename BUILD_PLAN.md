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
- `CLAUDE.md` referred to `SPEC.md`, but the file is named
  `Agent Hub — v0.1 Spec.md`. Fixed 2026-12-20 (RV5).

# Build plan, v0.3 (written 2026-11-26; done except the printer's real check)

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

# Build plan, v0.4 (written 2026-11-27; built, step 7 is open)

Dan, 2026-11-27: start v0.4 now. The printer's real check waits until
Dan is ready to root the K1 SE.

Goal: describe a project (a game, say) once and let the hub split it into
steps, giving each step to the cheapest worker that can do it: a hub tool
(ComfyUI, Blender, OpenSCAD) or Qwen, which cost no tokens, and an agent
only where one is needed. Agents can still do any step; the hub just
prefers the free route when one exists.

Rules this plan keeps:

- **Still five concepts.** A plan is not stored as a table. It is the
  planner run's output file (`runs/<id>-plan.json`), and each step becomes
  an ordinary Task and Run, linked with `follows_run_id` like pipeline
  steps.
- **Nothing runs without Dan's approval.** The hub may *suggest* a tool
  for a step; it runs only after Dan approves the plan. This loosens
  v0.3's "a tool runs only when named on the task" to "a tool runs only
  when named on the task or in an approved plan". Still no automatic
  fallback from a tool to an agent at run time.
- **Qwen suggests, Python checks.** Qwen's output is never trusted as is:
  every step passes the same checks a hand-made tool task does
  (`pick_tool()`, `parse_params()`, `can_drive: [hub]`). A step that fails
  them goes to an agent, never to a broken tool run.
- **Qwen never writes game logic or Blender scripts** (agent-kit rule).
  It plans, and drafts text.

Steps:

- [x] 1. Plan format and checker (`app/planner.py`, pure, no model).
       A step is `{title, worker, params, reason, after}` where `worker` is
       a tool name, `ollama`, or `agent` (plus optional task type for the
       router). `check_plan(steps, tools, tool_health)` returns each step
       as `ok`, `moved to agent` (with why) or `dropped` (empty or
       duplicate). Tests with hand-written plans, including bad JSON,
       unknown tools, bad params and loops in `after`. Update
       `ARCHITECTURE.md`.
       - [x] Built 2026-11-27, 22 tests in `tests/test_planner.py`.
             Changes from the sketch: `params` is `input` (it is the brief
             for Qwen and agent steps), steps also carry `file` and
             `task_type`, and a fourth verdict, `blocked`, for a tool or
             Ollama that exists but can't run now: shown, never moved to
             an agent silently. The 12-step limit is `MAX_STEPS` for now;
             it moves to `config/planner.yaml` in step 2
- [x] 2. Keyword rules (`config/planner.yaml`): a short list that sends
       obvious steps to a worker before Qwen is asked (sprite, texture,
       concept art, icon → `comfyui`; item list, flavor text, dialogue,
       names → `ollama`; code, gameplay, build → `agent`). Per project
       type, so `3d-print` can add its own. Tests for the matcher.
- [x] 3. Planner run: a "Plan" box on the project page (a big text area
       plus Make plan). The hub sends the description, the project type's
       tools and each tool's parameter docstring to a cheap agent, asking
       for JSON only. It is an ordinary agent run through the router
       (quota-aware, run log); its output is parsed, checked (step 1) and
       saved as `runs/<id>-plan.json`. If the output can't be parsed, the
       run fails with the raw text in the log and Dan can retry or edit by
       hand. Test with a stand-in agent that returns fixed JSON.
       - [x] Decided (Dan, 2026-11-27): a cheap agent writes the plan, not
             Qwen. A plan is made once per milestone, so it is where a few
             thousand tokens pay off most; Qwen does the high-volume text
             steps instead
       - [x] Decided (Dan, 2026-11-27): when Ollama is down, a Qwen step
             is not silently given to an agent. The plan page says so and
             offers "Give this step to <cheap agent> instead (uses
             tokens)"; a step run that way says so in its run log
- [x] 4. Plan page: one row per step showing worker, parameters, reason
       and the checker's verdict. Dan can change a step's worker or
       parameters, delete steps, or add one, then Approve. Saving rechecks
       the plan. Tokens: show which steps are agent steps, so the cost is
       visible before approving.
- [x] 5. Running a plan: like the pipeline (`app/pipeline.py`), one step
       at a time, each its own task and run, the project busy until it
       ends. Differences from the pipeline: agent steps go through the
       router as usual (quota-aware); Qwen text steps write their answer to
       the file the step names (e.g. `notes/items.md`). On a failed step
       the plan stops and the plan page offers Retry step / Skip step /
       Stop. Steps that don't depend on the failed one (through `after`)
       keep running (Dan, 2026-11-27); only its dependants wait.
       - [x] Agent steps always go through the router (Dan, 2026-11-27).
             A plan step names `agent`, never a specific one. The one
             exception, proposed: a review step must not go to the agent
             that wrote the change it reviews (the router skips it), as
             agent-kit's `ak-review` already does
       - [x] Steps 2-5 built 2026-11-27 (Dan: "do 2-5"). 17 tests in
             `tests/test_plans.py`, 11 more in `tests/test_planner.py`;
             ARCHITECTURE.md "Plans" describes it. Differences from the
             sketch: the rules also hint on agent steps and fill in a
             missing worker; a step that can't start (no agent) fails
             without a run; agent steps use the default model until the
             quality setting (6b). Not yet checked with the real CLIs
- [x] 6. Blender models with no agent. Today the Blender tool only
       inspects, previews and exports existing `.blend` files. Pick one
       or more with Dan:
       - [x] a. Hub-owned generators: a few parametric `bpy` scripts in
             `app/tools/scripts/` (blockout crate, rock, tree, terrain from
             a heightmap), run with `make=<generator>` and parameters.
             Zero tokens, limited shapes
       - [x] b. Agent writes a script once: an agent step writes a
             project script (`.ai/blender/<name>.py`), and later steps run
             it with new parameters as a Blender tool run. Tokens once,
             then free
       - [x] c. Image to 3D: a ComfyUI image-to-3D workflow (Hunyuan3D,
             TRELLIS or similar, if Dan installs one) makes a mesh from a
             concept image, then the Blender tool cleans up and exports it.
             Needs the ComfyUI tool to save mesh outputs, not only images
             - Dan (2026-11-27): open to installing whatever ComfyUI needs,
               and fine with slow runs. Try c first. The limit is the
               laptop's 8 GB of VRAM, not time: pick models and
               low-VRAM modes that fit, and check what each one needs
               before downloading anything
             - Research (2026-11-27): ComfyUI 0.42.1 already has the
               nodes built in (`nodes_trellis2.py`, `nodes_hunyuan3d.py`,
               `nodes_save_3d.py`, mesh post-processing) and an "Image to
               Model (Hunyuan3d 2.1)" blueprint. No 3D model weights are
               downloaded yet. Reported VRAM, from guides that disagree:
               Hunyuan3D 2 mini shape ~5 GB, standard shape ~6 GB, shape
               plus texture ~12 GB (2.1 paint 20 GB+); TRELLIS.2 is
               officially 24 GB, but guides report ~6-8 GB at 512 with low
               VRAM on and texture baking off
             - Plan: try Hunyuan3D 2 mini or 2.1 shape-only first (fits
               8 GB), then TRELLIS.2 at 512 with ComfyUI's `--lowvram`
               (agent-kit's lowvram launcher already uses it). Texture in
               Blender instead: project the concept image onto the mesh,
               so the paint models aren't needed. Check each model's
               download size and licence with Dan before downloading
             - Hunyuan3D 2 mini (looked up 2026-11-27): 0.6B shape model,
               ~5 GB VRAM. Files: `hunyuan3d-dit-v2-mini/model.fp16.safetensors`
               (3.82 GB) + `hunyuan3d-vae-v2-mini/model.fp16.safetensors`
               (428 MB), about 4.3 GB. ComfyUI's docs don't cover a native
               2 mini workflow (only 2.0, 2mv and 2.1, the 2.1 checkpoint
               ~7.4 GB in `models/checkpoints/`), so whether its native
               nodes load 2 mini is untested
             - Licence: Tencent Hunyuan 3D 2.0 Community License. Not
               licensed in the EU, UK or South Korea (outputs included).
               Free below 1 million monthly users; Tencent claims no rights
               in outputs; outputs may not be used to train other AI
               models; Hong Kong law
             - Test (Dan chose 2.1 first, 2026-11-27). The 2.1 checkpoint
               was already in `models/checkpoints/` (7.37 GB), so nothing
               was downloaded. Crate concept image from z-image-turbo
               (seed 42), then the 2.1 blueprint's settings by API
               (30 steps, cfg 5, octree 256, surface net 0.6), shape only:
               - Works on 8 GB: ~100-115 s per mesh, peak ~7.3 GB VRAM
                 (whole GPU, under `--lowvram`)
               - First try made a flat disc under the crate: the white
                 background's shadow became geometry. Fixed by cutting the
                 object out first with ComfyUI's built-in RemoveBackground
                 (BiRefNet, already installed) and pasting it on pure
                 white. Clean crate, bolts and all
               - Far too dense for a game: 867k triangles. Blender's
                 Decimate stops at ~12k, which still reads as a crate but
                 loses the bolts and gets rough faces. Needs a better
                 reduction step (remesh, then decimate) in the Blender tool
               - No texture yet (grey mesh)
             - So the hub's chain would be: ComfyUI image → cutout →
               Hunyuan3D 2.1 shape → Blender clean-up, reduce, texture
               from the concept image → GLB. The ComfyUI tool needs to
               save `.glb` outputs as well as images
             - Clean-up test (2026-11-27), one Blender script:
               - Reduce: voxel remesh (160 voxels across) then Decimate to
                 a triangle budget. 867k → 5,000 triangles, clean shape,
                 corner bolts still visible. Good enough for game props;
                 the budget belongs in the speed/quality setting (6b)
               - Texture, try 1: project the single concept image flat
                 from the front. Doesn't work: the image is a perspective
                 three-quarter view, so wood, metal and background land in
                 the wrong places, and the back gets a mirrored smear
               - Texture, try 2: a seamless wood texture from ComfyUI,
                 box-projected from six sides. Even all round, reads as a
                 wooden crate, but one material for the whole object
                 (metal corners become wood). Fine for filler props
                 (rocks, crates, planks), not for hero assets
               - Proper per-part colour still needs a texture model.
                 Next to test: TRELLIS.2's built-in texture stage at 512
                 under `--lowvram` (reported ~6-8 GB), or more views of
                 the object (Hunyuan3D-2mv) projected from several sides
             - TRELLIS.2 test (2026-11-27). Downloaded with Dan's OK (8.1
               GB, Comfy-Org repos tagged MIT; the DINOv3 encoder comes
               from Meta under its own licence): `trellis_2_int8_convrot`
               (diffusion_models), `trellis_2_shape_vae_bf16` and
               `trellis_2_texture_vae_bf16` (vae), `dino_v3_L_naf_fp32`
               (clip_vision). Pixal3D not downloaded. Ran ComfyUI's
               "Pixal3D & TRELLIS.2: Image to Model" template by API with
               the TRELLIS.2 switch on, upsample 1024 (template: 1536),
               stopping at `PaintMesh` (vertex colours), same crate image:
               - Works on 8 GB: 357 s, peak ~7.2 GB VRAM. Its own
                 background removal, so no cutout step needed
               - Right colours on every side: brown wood, grey metal
                 corners and bolts. This is the texture answer
               - Raw mesh is 19M triangles in many small pieces; Blender's
                 Decimate can't get it under ~1.08M, even in repeated passes
               - Fix (one Blender script, 93 s): copy → voxel remesh →
                 decimate to 5,000 triangles → Smart UV → Cycles bake of
                 the original's vertex colours (as emission, so no
                 lighting gets baked in) into a 1024 px texture. Result:
                 5,000-triangle crate, 1.1 MB GLB, wood grain and metal
                 corners kept
             - Decision for the plan: TRELLIS.2 for models; Hunyuan3D 2.1
               only as a faster shape-only option (`fast` in step 6b).
               Hub chain: ComfyUI concept image → TRELLIS.2 (shape +
               colours) → Blender remesh, reduce, bake → GLB. Settings
               for 6b: upsample resolution, triangle budget, texture size
       - [x] Dan (2026-11-27): makes all kinds of games and apps, so
             style varies. Keep a and b too: a for quick filler and
             prototypes, b when an exact shape matters, c for most models.
             The planner picks the route; Dan can change it per step
       - Not in v0.4: rigged or animated characters. None of a, b or c does them.
             Possible later: Blender's auto-rigging (Rigify plus automatic
             weights) on a TRELLIS.2 humanoid, as an agent-written script
             (option b). Out of v0.4 unless Dan asks
       - [x] Blender also renders 3D models to 2D sprites (fixed camera,
             8 directions, transparent background), so 2D games can use
             the same chain. Proposed as a Blender tool action
       - [x] Built 2026-11-27 (Dan: "finish the rest of the steps"): five
             tools, `model3d` (c), `mesh_finish` (c), `sprites`,
             `blender_make` (a: crate, rock, tree, terrain) and
             `blender_script` (b, hub only, never offered over MCP);
             `comfyui` gained `name=`; the `game` type lists them and the
             planner's brief has the 3D recipe. 26 tests in
             `tests/test_model_tools.py`. Real run on a throwaway folder
             with the crate concept image: four generators 7 s each;
             model3d (res 1024) 390 s, 21.2M-triangle raw mesh; mesh_finish
             124 s, 546k after remesh, 5,000 triangles, 1024 px texture,
             1.1 MB GLB, wood and metal corners kept; sprites 8 x 128 px in
             8 s. Not yet run from a plan with real agents
- [x] 6b. Speed/quality setting (Dan, 2026-11-27). One setting with three
       positions, `fast`, `balanced`, `best`, in Settings with an
       override per plan or task. `config/quality.yaml` maps each position
       to each tool's own parameters, so tools stay unaware of the
       setting: e.g. ComfyUI's workflow, steps and size; image-to-3D's
       mesh resolution and whether to texture; Blender's preview samples.
       A task's own `name=value` lines always win. The run log records
       the position used. Tests for the mapping.
       - [x] Dan (2026-11-27): the setting also picks the agent model for
             agent steps, e.g. `fast` a small model, `best` the strongest.
             The models per position go in `config/quality.yaml`; the
             router still picks the agent, and the run page shows the
             model so the cost is visible
       - [x] Built 2026-11-27: `app/quality.py`, `config/quality.yaml`,
             a Quality list in the header (saves `default`), on the task
             form and on the plan page. 9 tests in `tests/test_quality.py`.
             Only the balanced values have been tried for real; res 512
             and 1536 (TRELLIS.2) are untested on the 8 GB GPU
- [ ] 7. Walk through the v0.4 done criteria (approved 2026-11-27) on a throwaway hub with a small game description, e.g. "a
       top-down farming game with 5 crops, a shop and a day/night cycle".
       Expect: textures and crop sprites from ComfyUI, item and shop text
       from Qwen, code steps for an agent, all from one approved plan.
       Update `ARCHITECTURE.md` and the README.

## v0.4 done criteria (approved by Dan, 2026-11-27, sprite action included)

Checked on a throwaway hub with the real programs, like v0.3.

- [ ] Make plan on the farming-game description gives at most 12 steps,
      each with a worker, parameters and a reason; the checker's verdict
      shows on every row. A plan of 13+ steps is refused with "split this
      into milestones".
- [ ] A step naming a tool that doesn't exist, or with bad parameters, is
      shown as "moved to agent" with the reason, never run as a broken
      tool run.
- [ ] Nothing runs before Approve. Agent steps are marked as using tokens,
      with the model the quality setting will pick.
- [ ] After Approve: ComfyUI makes the textures and sprites, Qwen writes
      the item and shop text to the files the steps name, and agent steps
      go through the router. Each step is its own task and run, linked
      "Follows" / "Next".
- [ ] With one step made to fail, steps that don't depend on it still
      run; its dependants wait, and the plan page offers Retry / Skip /
      Stop.
- [ ] With Ollama stopped, a Qwen step says so and offers the cheap-agent
      button; used, its run log says "Ollama was down".
- [ ] A review step never goes to the agent that wrote the change.
- [ ] Image to 3D, no agent: a concept image becomes a GLB through
      TRELLIS.2 and the Blender clean-up, within the quality setting's
      triangle budget and texture size, coloured on every side.
- [ ] `fast` and `best` give visibly different results (TRELLIS.2
      resolution, triangle budget, texture size, agent model), and each
      run log records the position used.
- [ ] Blender renders one model to 8-direction sprites on a transparent
      background (if the sprite action is kept in v0.4).
- [ ] Tests pass for the checker, the keyword rules, the quality mapping
      and the plan runner. `ARCHITECTURE.md` and the README describe
      plans, the quality setting and the 3D chain.

Open questions for Dan:

- None right now.

Decided:

- Plan size (Dan, 2026-11-27): one milestone at a time, at most 12 steps
  (`max_plan_steps: 12` in `config/planner.yaml`). The planner is asked to
  stay within it; a longer plan is refused by the checker (step 1) with
  "split this into milestones". Later milestones are planned after earlier
  ones finish, from what was actually built

Walkthrough fixes (decided by Dan, 2026-11-27; steps W1-W4):

- [x] W1. **Balance agents.** Seen: plan 30 in the Test project gave all
      7 code steps to Codex and the 2 text steps to Claude Code; Gemini
      got nothing, because the router takes the type's or routing.yaml's
      default and quota only skips an agent past 90% of a window.
      Decided: "most quota left". When the agent is picked automatically
      (plans and the task form's auto), every available agent except
      Ollama is a candidate and the one with the lowest score wins:
      - score = its fullest window's percent used; an unknown percent
        counts as 50%
      - in a plan, each step already given to that agent adds 5 points
        (`plan_spread: 0.05` in routing.yaml), so a plan doesn't pile
        onto one agent while the gauges catch up
      - ties go to the old order (type default, routing.yaml default,
        fallback list); an agent chosen on the task always runs; the
        90% reserve stays as it is
      - the run log says why, e.g. "most quota left: gemini 20%, codex
        45%, claude_code 60%"
      Done when: router tests cover the score, unknown quota, plan spread,
      ties and a chosen agent; a plan's agent steps spread across agents
      - [x] Built 2026-11-27: `pick_agent(..., quota, given)` in
            `app/router.py`, `_plan_agents()` in `main.py` (plan steps and
            the plan page's cost preview), `plan_spread` in routing.yaml.
            8 new tests (7 router, 1 plan). Not yet seen with real
            gauges: Gemini's usage may read as unknown (50%)
- [x] W2. **Independent review of every plan.** Decided: "whoever is
      left". The hub adds a final review step to every plan that has an
      agent step (added again on Save if it was deleted), waiting for
      every agent step. When it runs, it goes to an agent that ran none
      of the plan's steps. If every available agent wrote something, the
      step stops with "every agent worked on this plan" and you pick
      who reviews, as with Give to agent. The plan page shows a warning
      before Approve when fewer than two agents are available. Not
      covered: single tasks outside plans.
      Done when: tests for the added step, for the exclusion of every
      author, and for the stop when none is left
      - [x] Built 2026-11-27: `planner._final_review()`, `final` on steps,
            `_prepare_step()` and the `reviewer` action in `main.py`,
            "Review with <agent>" buttons and the warning on the plan
            page. 7 new tests (5 checker, 2 plan). Not browser-checked
            yet (W4 rebuilds that page). Note: with W1 spreading work,
            a plan with 3+ agent steps can use all three agents, and
            then the review always stops to ask
- [x] W3. **Opening the game.** Seen: double-clicking the Test project's
      `index.html` showed nothing; browsers block `<script type="module">`
      and `fetch()` from `file://`. Served over HTTP it works (the farm
      draws and the keys work). Decided: both:
      - a **Play** button on the project page, shown when the project has
        an `index.html`, opens `/projects/<id>/play/` from the hub itself
        (localhost; only files inside that project folder, never `.git`
        or `runs/`)
      - game projects get a convention that briefs carry: a web game must
        also work when `index.html` is opened by double-click (classic
        scripts, data in `.js` files, no `fetch()` of local files)
      Done when: tests for the play route (serves a file, refuses `..`,
      `.git` and `runs/`) and for the convention in a new game project's
      brief
      - [x] Built 2026-11-27: `app/play.py`, the route and button in
            `main.py` and `project.html`, `conventions` in
            `types/game.yaml`. 5 tests in `tests/test_play.py`. Only a
            top-level `index.html` gets the button. Existing projects
            (like Test) don't get the convention by themselves
- [x] W4. **Plan page as one table.** Seen: the table of a running plan
      reads well; the draft's long list of step boxes is tedious.
      Proposed (defaults, Dan to confirm):
      - drafts use the same table as running plans: number, title,
        worker, waits for, verdict, cost, status
      - each row has a ▸ arrow that opens it in place (a click, not
        hover: hover closes while you type) to edit the input, worker,
        task type, file and "waits for", with the reason and hint shown;
        Save and check stays one button for the whole table
      - each row gets **Run** in a draft: it checks and runs only that
        step, and only when the steps it waits for are done (else the
        button says what it waits for). The plan stays a draft;
        Approve and run later runs only what is left
      - Retry, Skip and Give to agent move into the row's actions
        while a plan runs, as now
      Done when: tests for running one step of a draft (refused while
      it waits, the rest stays draft, Approve skips steps already done),
      and a browser check of the table
      - [x] Built 2026-11-27 (Dan: "Start W4", taking the defaults):
            `_plan.html` rewritten as one table, `web/plan.js` for the
            ▸ rows, `single` in `plans.py`, `.../steps/<n>/run`. A step
            that ran is matched through edits on title, worker and input;
            a done step can't be edited in a draft. 4 tests in
            `tests/test_plans.py`

## Layout and launching (decided by Dan, 2026-11-27; steps L1-L6)

Seen on the Super Sammy project: the project page is about 13,000 px tall
(the header's gauges and agent list, then Assets alone about 3,400 px),
Agent tools and Delete sit in the middle of daily work, a plan page opens
on its details instead of its steps, and a finished Godot game gave no
way to open it. Dan's answers: tabs, one plan/task box with a switch,
rendered pictures for 3D (no model-viewer download), and one Settings page
with tabs. Proposed order: L1 and L2 first (the game can't be opened
from the hub yet), then L3-L6.

- [x] L1. **The game rule fits the game.** W3's double-click rule is for
      plain HTML/JS games; a Godot web export can't follow it (run 52
      said so). `types/game.yaml` words it "a plain HTML/JS web game (no
      engine)", and engine games are told nothing about `file://`.
      Super Sammy's `project.yaml` gets the same wording, with Dan's OK.
      Done when: the test for the brief rule checks the new wording
      - [x] Built 2026-11-27 (Dan: "Start L1 and L2"); Super Sammy's
            `project.yaml` updated (not committed there; its next run's
            snapshot commits it)
- [x] L2. **Play ▾ on the project's title bar.** A menu of what the hub
      finds in the folder:
      - `index.html` at the top: **In the browser** (the W3 route)
      - `project.godot`: **Run in Godot** and **Open in the Godot
        editor**. The hub starts Godot detached (`--path <folder>`,
        `-e` for the editor), never waits for it and never runs it
        headless for the user. Godot's path goes in
        `config/capabilities.yaml` (a `godot` entry), never hardcoded
      - exported builds under `build/` (`.exe`, `build/web/index.html`):
        one item each
      With nothing found, no Play. Local only, like the rest of the hub.
      Done when: tests for what the menu offers for each kind of folder,
      and that a launch starts the configured program with the right
      arguments (a fake program, nothing real started)
      - [x] Built 2026-11-27: `app/launch.py`, `_play_menu.html`, POST
            `.../launch`, a `godot` entry in `capabilities.yaml` (the
            winget install, the windowless exe). 7 tests in
            `tests/test_launch.py`. Sits where W3's button was until L4
            builds the title bar
- [x] L3. **Settings page with tabs.** The header's gear opens
      `/settings`:
      - **General**: theme, quality default, close with the browser
      - **Agents and tools**: what is available, why not, and Recheck
        (moved out of the header, so the header is the gauges and the
        gear)
      - **This project** (when opened from a project): Agent tools and
        Delete project
      Done when: tests that each tab shows its parts and that Delete and
      Agent tools still work from there; browser check
      - [x] Built 2026-11-27: `settings.html`, `GET /settings`, POST
            `/settings/close-with-browser`; the header keeps a Settings
            link that counts agents down; the project page links to
            Project settings until L4's title bar. 3 new tests, 6 moved
- [x] L4. **The project page with tabs.** A one-line title bar (name,
      type, Play ▾, gear); a **What next?** box with Make a plan
      (default) and One task, where One task shows the task's extra
      fields; then tabs **Plans**, **Run log**, **Assets** (the last tab
      is remembered). Done when: tests that each tab's content and both
      forms still post as before; browser check of the height
      - [x] Built 2026-11-27: `project.html` rewritten, `_plan_form.html`
            split from `_plans.html`, `web/tabs.js`. A follow-up opens on
            One task. 3 new tests in `tests/test_main.py`
- [x] L5. **Plan page opens on its steps.** The title reads "Plan #42:
      <one line>" (the description's first line, at most 80 characters,
      no tokens), in the Plans list too. Project, planned by, the full
      description and quality fold under **Details**, closed. Done when:
      a test for the one-line summary; browser check
      - [x] Built 2026-11-27: `plans.summary()`, the `plan_summary`
            filter, `_plan.html`'s head. 2 tests in `tests/test_plans.py`
- [x] L6. **See what a step made.** A **Show** button on each step that
      has a run opens it in the table with the files the run changed:
      images inline, a `.glb` or `.blend` as its rendered preview PNG when
      there is one (`sprites`, `blender preview`), sounds (`.wav`, `.ogg`,
      `.mp3`) with a player, text and Markdown as their first lines,
      anything else as its name. Files come from the W3 route (inside the
      project only, never `.git` or `runs/`). Done when: tests for which
      preview each file type gets and that run files are refused; browser
      check
      - [x] Built 2026-11-27: `app/outputs.py`, `GET /runs/<id>/outputs`,
            `_outputs.html`, Show in `_plan.html`. 3 tests in
            `tests/test_outputs.py`, 1 in `tests/test_plans.py`. Godot's
            `.import`/`.uid` files are counted, not listed

## After v0.3

- Later items from the spec: local AI installer wizard, MCP server,
  theme sharing
- **To try (Dan, 2026-12-10): Sculta** (formerly Forma,
  github.com/wrong-nebula/sculta), a free, GPL-3.0 headless 3D modeller
  for agents (`npm install sculta-3d`; CLI and MCP; exports GLB, OBJ, STL,
  3MF, STEP). Use it *alongside* Blender, not instead: Sculta for
  exact-shape parts (route b), Blender for textures, remesh/bake, LODs,
  sprites and rigging. Its own benchmark claims ~80x faster start-up,
  ~3.5x fewer tokens and Haiku 6/6 on 6 tasks (after its v0.2 fixes), all
  self-reported. No image textures or rigging; still young (v0.4.6).
  - Trial 2026-12-10 (Haiku 5.5, 5 runs per arm, one exact-size crate:
    open top, bevels, two handle slots; scored by the same Blender
    import check): Sculta 5/5 pass vs Blender-only 3/5 (both Blender
    misses were built 1000x too big, mm used as metres, and the model
    called them done). Sculta ~1.9x fewer output tokens (3.5k vs 6.7k),
    ~0.65x the cost, ~40 s vs ~67 s model time; tool run ~0.1 s vs
    ~2.5 s. Neither was reliably right first try: every Sculta run hit
    the same bevel-then-shell error and fixed it from Sculta's message.
    Its GLBs import into Blender cleanly. Verdict: worth adding for
    exact-size hard-surface parts, Blender for the rest. Small sample,
    one part type that suits Sculta
  - [x] Integrated 2026-12-10 (Dan: "let's start getting this integrated"),
    steps SC1-SC5 in `.ai/plans/sculta-tool.md`: the `sculta` tool
    (`app/tools/sculta.py`), offered in game and 3d-print projects with a
    planner recipe, and Sculta's own guide in the brief of an agent that
    writes a `.sculta` script. SC6 (install from the Tools panel) waits
    for Dan
  - [x] Next (Dan, 2026-12-16): Sculta 0.4.7, plus Hullyeah (mesh
    conditioning, collision hulls) and BoneDry (rigging, animation),
    trialled against Blender on quality, speed and tokens with Dan as a
    judge, then only the winners integrated: steps MT1-MT7 in
    `.ai/plans/mesh-tools.md`
  - Trial 2026-12-16/17 (MT4-MT5; Haiku 5.5, 5 runs per arm, same brief
    per arm; shared check, Sonnet AI judge and Dan, both blind; medians,
    cost is the 5 runs together, timed-out runs estimated from tokens):

    | Task | Arm | Check | Dan | AI | Wall s | Tokens | Cost |
    |---|---|---|---|---|---|---|---|
    | bracket | Sculta | 5/5 | 5.0 | 5.0 | 35 | 128k | $0.03 |
    | bracket | Blender | 5/5 | 5.0 | 5.0 | 51 | 93k | $0.04 |
    | crate | Sculta | 5/5 | 5.0 | 4.2 | 37 | 217k | $0.04 |
    | crate | Blender | 5/5 | 5.0 | 4.2 | 51 | 83k | $0.04 |
    | conditioning, fighter | Hullyeah | 3/5 | 2.8 | 3.8 | 1554 | 1.3M | $0.19 |
    | conditioning, fighter | Blender | 4/5 | 1.8 | 4.0 | 1430 | 3.9M | $1.78 |
    | conditioning, walker | Hullyeah | 3/5, 3 timed out | 1.7 (3 sheets) | 4.0 | 2400 | 0.7M | $0.19 |
    | conditioning, walker | Blender | 5/5 | 2.8 | 3.8 | 989 | 4.1M | $1.14 |
    | rig | BoneDry | 5/5 | 1.0 | 2.0 | 247 | 3.1M | $0.68 |
    | rig | Blender | 1/5 | 2.6 | 3.0 | 284 | 0.8M | $0.29 |

    - Sculta: as good as Blender on both parts (all perfect to Dan),
      about 30% faster, similar cost, more tokens.
    - Hullyeah: about a tenth of Blender's cost; on the fighter Dan
      scored it above Blender, on the walker (1.3M tris) it timed out
      3 of 5 times and scored below. Neither arm made conditioning Dan
      liked: best 4-5 only on two Blender walker runs.
    - BoneDry: passes every structural check but Dan scored every rig 1
      (the AI judge 2): stiff T-pose arms, legs barely stepping. The
      shared check measures structure, not whether the motion is good.
    - The AI judge was much kinder than Dan on conditioning (about 4 vs
      2) and missed the gap on rigs; it can't replace Dan's eye here.
    - Verdict (Dan, 2026-12-17): keep Sculta and Hullyeah, drop BoneDry.
  - [x] Integrated 2026-12-17 (MT6-MT7): `app/tools/hullyeah.py`, full mode
    for raw meshes up to 200k triangles (bigger ones go to mesh_finish),
    collision mode for any finished model; offered in game projects, after
    mesh_finish in the planner's 3D recipe. BoneDry's entry and folder
    removed. Sculta on 0.4.7
- **Later, re-evaluate (Dan, 2026-12-16): Jolteon and RootCause**
  (github.com/wrong-nebula). Jolteon is a headless renderer (overlaps the
  previews Sculta and Blender already make; no release yet); RootCause
  makes procedural trees, terrain and biomes for game worlds (a week old,
  no release). Neither shows a licence on GitHub. The npm package `jolteon` is someone
  else's: never install it
- **Last, before going public:** Grok adapter (xAI API, paid per token).
  Only once Dan decides to spend on it; the browser fallback in the spec
  stays out (official APIs and CLIs only, rule 7).

## Standing projects (decided by Dan, 2026-12-02; steps S1-S3)

Next after the social and website types: two projects that always exist,
then the Metricool scheduling tool. Still five concepts: both are ordinary
projects of two new types marked `standing: true`. The hub creates each at
startup if it is missing, pins it, and refuses to delete it; standing types
are not offered in the add-project forms.

- [x] S1. **Ideas** (`types/ideas.yaml`), for spitballing. An idea is a
      task thread answered by Qwen (free, local); follow-ups continue the
      thread, and **Give to agent** sends the next reply through the router
      (uses tokens). **Make this a project** opens a form prefilled with a
      name from the idea's title, a guessed type and the idea as the goal.
      Creating it saves the whole thread as `notes/idea.md` in the first
      commit, opens the new project with Make a plan prefilled, and marks
      the idea promoted with a link (`notes/promoted.json` in Ideas).
      Done when: tests for creating the standing projects (once, pinned,
      not deletable), the idea list, and promoting an idea
- [x] S2. **Sketchbook** (`types/sketchbook.yaml`), for one-off images.
      A prompt box runs ComfyUI; the page is a gallery. Each image offers
      **Again** (new seed, or another quality position), **Rewrite with
      Qwen** for the prompt, and **Send to project** (copies it into that
      project's `assets/generated/`, never `assets/final/`)
      - Built 2026-12-02. Again has no quality choice: `config/quality.yaml`
        has no ComfyUI entries and there is one workflow, so it would change
        nothing. Images go to `assets/generated/sketchbook/` in the target
- [ ] S3. Metricool scheduling (M1-M4 built 2026-12-02; only M5 is open)
      - Decided (Dan): stay on the current Metricool plan, so no API (that
        needs Advanced). Route: Metricool's MCP, used by an agent in social
        projects. Each post costs tokens; Free is capped at 20 scheduled
        posts a month
      - Decided (Dan): schedule on Dan's click in the hub. The hub shows the
        exact media, captions, networks and time and the duplicate check;
        one click submits each platform once, records the IDs in
        publish-record.md, never retries on its own, and checks until each
        post is Published or Error
      - Test draft (Dan's OK, 2026-12-02), through the official connector
        `https://ai.metricool.com/mcp` (OAuth), brand 7607067, Europe/Berlin,
        networks facebook, instagram, tiktok. One draft (`draft: true`,
        `autoPublish: false`, TikTok `SELF_ONLY`) for 9 Dec, post id
        450822642, uuid -2443746444693845619. Dan deletes it in Metricool
        (the MCP has no delete). Found:
        - Media is a list of public URLs (Google Drive and Dropbox links are
          uploaded automatically). Metricool copied the image to
          static.metricool.com when the post was made, so the link only has
          to be public at that moment, not until publication
        - One post with three networks is one post id, with a status per
          network (PENDING ...). Whether Free's 20 a month counts it once
          or three times is still unconfirmed
        - TikTok needs `tiktokData.title`; the call fails without it
        - getScheduledPosts lists drafts too (the duplicate check works),
          but only posts not yet published: the MCP can't read a post's
          Published status or public URL afterwards. Checking those needs
          the live pages (as the Social Media Manager does now)
        - No delete tool; update and send-for-review exist
      - Decided (Dan, 2026-12-02): media links come from Google Drive
        (Drive for desktop is installed, G:\My Drive). Metricool needs
        Google Drive linked in its own settings to fetch Drive links
      - Steps (proposed, each tested and reviewed on its own):
        - [x] M1. **Drive links** (`app/gdrive.py`, urllib, no new
              dependency). Uploads a file to a `AgentHub posts` Drive folder
              through the Drive API (no waiting on the sync app), shares it
              "anyone with the link", returns the link. Scope `drive.file`:
              the hub only sees files it made. One-time setup by Dan: a
              Google Cloud OAuth client for a desktop app; its id and secret
              and the refresh token live in `data/` (gitignored), never in
              git. Settings gets **Connect Google Drive** (loopback sign-in).
              Tests with a fake Drive server
        - [x] M2. **Post packages** (`app/social_post.py`, pure).
              *Changed when built:* the existing `manifest.json` files are
              free-form and differ from post to post (captions as files,
              inline or missing; `platforms` or `captions` or neither), so
              the hub reads its own fixed `post.yaml` instead, which the
              social type's conventions now ask for. The time carries its
              UTC offset (no time-zone database on this Windows Python
              without a new dependency). Networks with the same caption
              share one Metricool post. Was: reads a
              post's `manifest.json` as the Social Media Manager already
              writes it: media (`video` or `media`), `publication_time`,
              `timezone`, `platforms.<network>.caption` (a file). Checks
              before anything is sent: the time is in the future, Instagram
              and TikTok have media, TikTok has a title, every caption file
              exists; and hashes each file, so an approval covers exactly
              these bytes. Builds the exact `createScheduledPost` JSON
              (`draft: false`, `autoPublish: true`, network types from the
              manifest). Tests with sample packages
        - [x] M3. **Publish panel** on social projects: one row per post
              package with its media, captions per network, time, hashes,
              checker verdict and Metricool state. **Schedule** is the only
              way to send it, and only for a package with no Metricool uuid
              yet. On the click the hub writes the approval (time, hashes)
              to `publish-record.md` first
              - Built 2026-12-02: `app/publish_record.py`; the hub's own state
                is `metricool.json` in the post folder (approvals, and the
                Metricool ids M4 adds), so M4 writes there, not to the free-form
                `manifest.json`. The click is refused if a file changed since the
                page was opened
        - [x] M4. **The schedule run.** An ordinary agent task through the
              router (cheap model), with Metricool's MCP turned on for that
              run only. The hub writes the brief, with the exact JSON from M2
              and the Drive links from M1. The agent calls getScheduledPosts
              for that day; if a post with the same text and time exists it
              stops and reports it; else it calls createScheduledPost once
              and ends with one `METRICOOL: {id, uuid, plannerUrl}` line.
              The hub parses that line into `manifest.json` and
              `publish-record.md`. No retry on any error. Needs checking
              first: that `claude -p` can use the Metricool connector (a
              project `.mcp.json` entry for `https://ai.metricool.com/mcp`
              with a one-time sign-in, else the claude.ai connector)
              - Built 2026-12-02. Checked first: `claude -p` reaches Metricool
                through the claude.ai connector with no extra sign-in (read
                getBrandSettings and getScheduledPosts). Pinned to claude_code on
                haiku (`config/metricool.yaml`), not the router: only Claude Code
                has the connector. `--tools ""` hides MCP tools, so the run uses
                the default permission mode with only the two Metricool tools
                allowed. Results go to `metricool.json`, not `manifest.json`.
                Agent lines: METRICOOL / DUPLICATE / ERROR. Not yet run for real:
                needs Drive connected and a real post
        - [ ] M5. **Check** button: an agent run that lists the queue and
              reports each network's status for that uuid. Once a post
              leaves the queue the MCP can't see it, so "Published" and
              public URLs are confirmed on the live pages, outside this
              step
      - Open (Dan): Drive folder name; whether the panel also offers a
        **Save as draft** button (a Metricool draft, for checking there
        before Schedule)

## Git and GitHub (decided by Dan, 2026-12-04; steps GH1-GH6)

Dan, 2026-12-04: the hub creates repos, pushes, pulls and does branches,
locally and on GitHub, from a Git tab on each project and at creation.
New GitHub repos are private by default with a Public option; branch
actions are create, switch, merge into main, delete and pull requests; the
GitHub repo is offered both at New project / Import (checkbox, default
off) and from the Git tab. Built after G6 was merged to main. GitHub goes
through the `gh` CLI: Dan signs in once with `gh auth login`, the hub
never stores a token. Conflicts stop the action and list the files; the
hub never forces and never auto-resolves.

- [x] GH1. Local branches: Git tab with branch, uncommitted changes,
      New branch, Switch (Save changes and switch), Delete merged; locked
      while the project is busy. `app/gitops.py`, `_git.html`.
      Tests: `tests/test_gitops.py`, `tests/test_git_panel.py`
- [x] GH2. Merge into main: `merge --no-ff`; a conflict aborts the merge
      and lists the files. `gitops.merge_into_default()`, Merge button in
      `_git.html`. Before it (Dan, 2026-12-04): a permanent `uid` per
      project. Tests: `tests/test_gitops.py`, `tests/test_git_panel.py`,
      `tests/test_db.py`
- [x] GH3. GitHub link: Settings shows gh found / signed in; Create GitHub
      repo (private default) or Link existing URL; Push (`-u` the first
      time), Pull (`--ff-only`, then a separate Merge remote changes).
      Secret guard: refuse while `.env`, `client_secret*.json`, `*.pem`,
      `*.key` or `id_rsa*` are tracked
- [x] GH4. "Also create a GitHub repo" checkbox in New project and Import;
      a GitHub failure keeps the local project
- [x] GH5. Pull requests (`gh pr create`, list with links); delete the
      remote branch after merge, with a confirm
- [x] GH6. Real check on a throwaway private repo: create, branch, run a
      task on the branch, push, PR, merge, pull, delete branch
      Done 2026-12-04 in Dan's hub (project "GH6 Check", private repo
      Crazyh1803/GH6-Check): created with the New project box (private,
      main pushed, upstream set); branch feature/gh6-note from the panel;
      Ollama run 279 committed on it, and while it ran the panel was
      locked and a direct Push was refused; Push (upstream set); Open pull
      request made #1 with "Run 279" in its body; merged with `gh pr
      merge`; Switch to main, Pull fast-forwarded to the merge commit;
      Delete branch on GitHub removed it there, local branch kept. Found:
      Open pull request takes about 10 s with no sign it is working.

## Phone access (decided by Dan, 2026-12-07; steps PA1-PA8)

Dan, 2026-12-07: use the hub from his Android phone through Tailscale (the
full hub over `tailscale serve`, still listening on 127.0.0.1 only) and a
Telegram bot (notifications, `/new`, `/plan`, approve buttons; long polling,
one allowed chat id, no public URL). Each half works alone; `hub_url` links
them. WhatsApp, Signal, SMS and a native app were ruled out. Details and
open questions: `.ai/plans/phone-access.md`.

- [x] PA1. One function to start a task or plan, shared by the web form and
      the bot (`_start_task()` in `app/main.py`)
- [x] PA2. `hub_url` setting, page-link helper, README Tailscale setup with a
      tailnet grant for Dan's devices only, same-origin check on POSTs
- [x] PA3. Phone layout for run, plan and project pages; PWA manifest
      (icon left for an asset/* branch)
- [x] PA4. Bot, outgoing: run finished / failed, approval waiting, with links (real check: Dan creates the bot)
- [x] PA5. Bot commands: `/status`, `/runs`, `/new`, `/plan`, reply = follow-up (real check: Dan, from the phone)
- [x] PA6. Approve / Run / Skip buttons on plan steps; stale messages refused (real check: Dan, from the phone)
- [x] PA7. Keep the laptop awake while runs are active, only on AC power (real check: Dan, a long run while plugged in)
- [x] PA8. Real check from the phone on mobile data (done by Dan)
