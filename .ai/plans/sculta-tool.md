# Sculta as a hub tool, beside Blender (steps SC1-SC5)

Dan, 2026-12-10: "let's start getting this integrated". Trial result is in
`BUILD_PLAN.md` (After v0.3): Haiku 5/5 with Sculta vs 3/5 Blender-only on an
exact-size part, about half the tokens. Sculta makes exact-size hard-surface
parts; Blender keeps textures, remesh/bake, LODs, sprites, rigging.

Still five concepts: Sculta is one more Tool, like `openscad`. No stack
change: the hub runs it as a program (Node + Sculta's WASM), never imports it.

## How it works

- A project keeps scripts in `sculta/<name>.sculta` (written by an agent step
  or by hand). The `sculta` tool runs, for each one (or `file=`):
  `sculta eval --json --strict --out <out> --render <preview> <script>`.
  (`Tool.run` sends no stdin, so with parameters the hub writes the
  parameter lines plus the script to a temporary file and runs that.)
- Outputs by project type, from `config/capabilities.yaml` (`out_dir`,
  `format`) and overridable per task (`format=glb|stl|3mf|step|obj`):
  - game: `assets/models/<name>.glb`, preview `assets/previews/<name>.png`
    (same places as `blender_make`, so `mesh_finish` and `sprites` pick it up)
  - 3d-print: `stl/<name>.stl` (or `3mf`), preview beside it (like openscad)
- Every other task parameter becomes a line `name = value` put before the
  script (Sculta scalars), so a size change costs no tokens, like openscad's
  `-D`. Names must be identifiers; values numbers or quoted strings.
- The run log keeps Sculta's one-line observation per part (size, watertight,
  genus, volume), which is what an agent needs to fix its script.
- Exit codes: 0 ok, 1 script/export error, 3 not watertight (strict). Both
  fail the run with Sculta's own message.
- No heavy-job lock: a run is milliseconds on the CPU, no GPU, ~10 MB RAM.
- `can_drive: [hub, claude_code, codex, gemini]`: agents may run it over MCP.
  Unlike `blender_script` it can't run arbitrary code: the engine is a WASM
  module with no imports; the only file it reads is `load("...")` meshes.

## Steps

- [x] SC1. Install and capability entry. Dan approved the download
      (2026-12-10); `npm install -g sculta-3d@0.4.6` on Dan's laptop, and a
      `sculta` entry in `capabilities.yaml` (`sculta` on PATH; npm's
      `sculta.cmd` is found by `shutil.which`; `check: sculta --version`).
      The hub installer has no npm method (comfy_models, ollama_pull,
      venv_pip, git_pinned, winget), so a catalog entry waits for SC6.
- [x] SC2. `app/tools/sculta.py` (Tool subclass) + `tests/test_sculta.py`
      (23 tests, 2 run the real Sculta and skip without it). Overrides
      replace the script's own `name = value` line (or are added at the
      top), since a prepended line would be overwritten by the script.
      Format chooses the folder (`glb`/`obj` -> assets/models, `stl`/`3mf`/
      `step` -> stl/), so no per-type setting was needed.
- [x] SC3. Wired in: `sculta` in `types/game.yaml` and
      `types/3d-print.yaml`, and a planner recipe (`planner_brief`): agent
      writes `sculta/<part>.sculta` -> `sculta` step -> `sprites` for 2D
      games. No `mesh_finish` (its voxel remesh rounds exact edges).
      Changed from the plan: no `3d_model` capability entry and no keyword
      rule. Both hand a step straight to a tool, and `sculta` can't run
      until an agent has written the script, so the recipe does it instead.
- [x] SC4. Script-writing agents get the language: `Tool.guide()` (base:
      None), `Sculta.guide()` reads `SKILL.md` from the installed package,
      `app.tools.tool_guides()` picks guides for the type's tools the task
      names, and the packer adds a "Tool guides" section (cut last).
      Changed from the plan: no copy in `config/skills/`, because SKILL.md
      is GPL-3.0 and this repo is public; reading it in place also keeps it
      matched to the installed version.
- [x] SC5. `ARCHITECTURE.md` section (SC2-SC4), `BUILD_PLAN.md` and the
      scope line in `CLAUDE.md` updated, `ak-test`, `ak-review`.

- [ ] SC6. (Later, ask Dan) an `npm_pinned` install method in
      `app/install.py` and a `tool_catalog.yaml` entry, so another machine
      can install Sculta from the Tools panel.

## Not in this plan

- agent-kit `ak-sculta` (asset lane outside the hub): its own task in
  `~/agent-kit`.
- Sculta's own MCP server: agents reach it through the hub's tool instead.
- `.blend` export through Sculta's Blender bridge: `mesh_finish` already
  takes GLB.
