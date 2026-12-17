# Sculta update, Hullyeah and BoneDry, judged against Blender (steps MT1-MT7)

Dan, 2026-12-16: "write the plan to update Sculta, add Hullyeah and BoneDry.
Then test how they perform against Blender (quality, speed, tokens spent).
Let me be an additional judge on all three."

All three are headless Rust programs from github.com/wrong-nebula (CLI with
JSON output and an MCP server), so each is one more Tool, like `sculta` and
`openscad`. Still five concepts, no stack change: the hub runs them as
programs and never imports them.

| Tool | Version | Job in the hub | Blender job it competes with |
|---|---|---|---|
| Sculta | 0.4.6 -> 0.4.7 (npm `sculta-3d`) | exact-size hard-surface parts | `blender_make` / a hand-written bpy script |
| Hullyeah | v0.4.0 (GitHub release, `windows-x86_64.zip`) | raw mesh -> game-ready: clean, decimate, UV, LODs, collision hulls | `mesh_finish` (+ bpy for hulls and LODs) |
| BoneDry | v0.2.0 (GitHub release, `windows-x86_64.zip`) | rigging and procedural animation clips | Blender rigging and keyframes in bpy |

## Facts to keep in mind

- **Licences.** Sculta's npm package is GPL-3.0. Hullyeah's release zip
  carries a LICENSE (MIT or Apache-2.0), though the repo shows none.
  BoneDry has no licence anywhere, so all rights are reserved: fine to run
  on Dan's laptop, but nothing of BoneDry's (binary, SKILL.md, examples)
  goes into this public repo. Guides are read in place from the install,
  as SC4 did for Sculta (Hullyeah ships no SKILL.md; its guide is the
  output of `hullyeah spec`).
- **Downloads** need Dan's OK each time (name, source, size), and the
  SHA256 is checked against the release's `SHA256SUMS` file.
- **Install folder:** `<tool_install.tools_root>/<name>/<version>/` (from
  `config/settings.yaml`, `C:/AI/hub-tools` on Dan's laptop); the
  capability entry's `executable` is the full path, like openscad's.
- One heavy local job at a time still holds: Blender runs in the trial take
  the GPU lock; Sculta/Hullyeah/BoneDry are CPU and milliseconds, no lock.

## Steps

- [x] MT1. **Update Sculta to 0.4.7.** Done 2026-12-16 (Dan OK'd the
      npm install). An additive release (list iteration, tuple unpacking,
      floor division, MCP `--root`); no CLI flag the hub uses changed.
      Version bumped in `capabilities.yaml`, `app/tools/sculta.py`'s
      not-installed message and `ARCHITECTURE.md`; `tests/test_sculta.py`
      49 passed on 0.4.7 (real-Sculta tests included).
- [x] MT2. **Install Hullyeah and BoneDry, trial-only.** Done 2026-12-16
      (Dan: "Start MT2"). `hullyeah-v0.4.0-windows-x86_64.zip` (1.1 MB) and
      `bonedry-windows-x86_64.zip` v0.2.0 (0.99 MB) from the GitHub
      releases, both SHA256s match the release's sums file, unpacked to
      `C:/AI/hub-tools/hullyeah/0.4.0/` and `C:/AI/hub-tools/bonedry/0.2.0/`
      (by hand, so not in `installs.jsonl`). `hullyeah` and `bonedry`
      entries in `capabilities.yaml` (`can_drive: [hub]`, no Tool class,
      no project type offers them); the hub's `check_command` passes for
      both. Tool, recipe, inventory and Sculta tests: 176 passed.
- [x] MT3. **Trial harness** `.ai/trials/mesh-tools/` (script + briefs;
      outputs in `.ai/trials/mesh-tools/runs/`, git-ignored). For each task
      and arm it runs `claude -p --output-format stream-json` with
      **Haiku 5.5** (same model as the Sculta trial, so the numbers compare),
      5 runs per arm, the same brief per task, only the tool differs. The
      agent gets the tool's own guide plus a way to look at its result
      (Sculta/Hullyeah/BoneDry `inspect` or `--render`; Blender
      `scene_info` + `preview`).
      It records per run, from the stream:
      - **Speed:** wall time, model time (`duration_api_ms`), and total
        tool run time (sum of the tool's own process times).
      - **Tokens, split in two:** *create* = every turn up to the first
        output file written; *verify* = every turn after (inspecting,
        fixing, re-exporting). Input, output and cache tokens, plus cost.
      - **Pass/fail** from one shared check, the same for both arms: a
        headless Blender import of the output that reports size, tri count,
        watertight, and for each task the extra checks below.
      - The output files and one contact sheet per run (4 views, rendered
        by the same Blender script for both arms so the pictures are fair).

      Done 2026-12-16 (see `.ai/trials/mesh-tools/README.md`). As built:
      - Agent: `claude -p --restricted --setting-sources ""` (no CLAUDE.md,
        settings or MCP; checked), in a temp folder outside the repo; Bash
        allowed only for the arm's tool plus `ls mkdir cat head tail echo`.
        Blender's guide is `guides/blender.md` (with the hub's
        `mesh_finish.py`); the others are read from the installs.
      - A timing shim stands in for the tool on PATH. Any one call is
        stopped after 10 min (Blender's longest smoke call: ~2 min), tool
        processes left behind are stopped at the end of every run, Claude
        can't move calls to the background, and a run has a time limit
        (20 min; condition 30/40 min).
      - Inputs (Dan, 2026-12-16: "Shrink to 200k"): `fighter_raw` 203k and
        `walker_raw` 1.3M tris, a plain decimate of the raw meshes that keeps
        holes, loose bits and vertex colours (the walker's 75k loose pieces
        stop a plain decimate at 1.3M). Full size made one Hullyeah step take
        minutes and runs time out. The rig task starts from `fighter_20k`
        (remeshed). The 2026-12-10 crate brief wasn't kept, so `crate.md` is
        rebuilt from its description in `BUILD_PLAN.md`.
      - Smoke runs (number 99, left out of results): bracket Sculta and
        Blender PASS; condition_fighter Blender PASS (19 min, $0.39) and
        Hullyeah PASS (25 min, $0.04; two calls hit the 10-min limit:
        `uv_pack` hangs silently on a mesh that isn't remeshed first);
        rig BoneDry FAIL (it adds a stray 2 m icosphere to the GLB).
      - Check fixes from the smoke runs: GLB vertices welded before the
        watertight count; rig stray objects are a check of their own;
        `UCX_*` hulls beside a render mesh count as the hulls.
      - Review (Codex, 2 rounds, `.ai/reviews/mt-part*.md`): every HIGH and MED
        fixed. The blind AI judge sees only its own sheet; each run gets its own
        input copy; only processes a run marked (pid, image and start time,
        stopped through a verified handle) are ever stopped; first output timed
        by the file; results written atomically and an unchecked run resumes its
        check; checks for one solid (shared edges), LOD1/LOD2 size and shape,
        hull overreach over the hull surface, clip length, and limb motion as
        changed distances (so moving or turning the whole body doesn't count).
        `claude -p` has no turn limit, so `max_turns` was dropped.
      - `test_trial.py` (22 tests) and live checks: a real Hullyeah hang
        stopped at the per-call limit; a live bracket run end to end.
- [x] MT4. **Run the three trials**: 50 runs in all (Sculta 2 parts x 2
      arms x 5, Hullyeah 2 meshes x 2 x 5, BoneDry 1 x 2 x 5). The
      condition runs take up to 30-40 min each, so expect most of a day of
      laptop time, Blender arms one at a time.

      | Trial | Task (same brief for both arms) | Extra checks |
      |---|---|---|
      | Sculta 0.4.7 vs Blender | (a) the 2026-12-10 crate again, (b) a new part: an L-bracket 60x40x30 mm, 4 mm wall, two 5 mm bolt holes, filleted inside edge | size within 0.5 mm, watertight, holes present (section check) |
      | Hullyeah vs Blender | two raw meshes from the `model3d` tool (one organic, one hard-surface; made first if none exist): reduce to 5000 tris, UV + bake, 3 LODs, convex collision hulls | tri budget per LOD, UVs in 0-1 with no overlap, hulls convex and covering the mesh, silhouette difference vs raw |
      | BoneDry vs Blender | the organic mesh above as a simple humanoid: rig it, make an idle and a walk cycle, export GLB | skeleton present, skinned, two clips with looping first/last frames, no vertex explodes past 2x bounds |

      Two automatic judges first: the shared check (pass/fail) and an AI
      judge (Sonnet, blind, scores each contact sheet 1-5 against the
      brief). Neither knows which arm made what.

      **Done 2026-12-16/17** (`run_all.sh`, arms alternated run by run,
      Haiku 5.5, 15:48 to about 00:30). Shared check, 5 runs per arm:

      | Task | Arm | Pass | Median s | Median tokens (create / total) | Cost, finished runs |
      |---|---|---|---|---|---|
      | bracket | Sculta | 5/5 | 35 | 76k / 128k | $0.032 |
      | bracket | Blender | 5/5 | 51 | 23k / 93k | $0.035 |
      | crate | Sculta | 5/5 | 37 | 117k / 217k | $0.036 |
      | crate | Blender | 5/5 | 51 | 26k / 83k | $0.038 |
      | rig | BoneDry | 5/5 | 247 | 2.4M / 3.1M | $0.675 |
      | rig | Blender | 1/5 | 284 | 171k / 823k | $0.289 |
      | condition fighter | Hullyeah | 3/5 | 1554 | 483k / 1.3M | $0.188 |
      | condition fighter | Blender | 4/5 | 1430 | 441k / 3.9M | $1.624 (4 runs) |
      | condition walker | Hullyeah | 3/5 | 2400 (limit) | 315k / 0.7M | $0.108 (2 runs) |
      | condition walker | Blender | 5/5 | 989 | 256k / 4.1M | $1.140 |

      - Failures: rig Blender, walk stretches past 2x (2.10-2.47);
        Hullyeah fighter, hulls not convex (2) and too many hulls (1);
        Hullyeah walker, 3 runs hit the 40-min limit, 2 of them with no
        output (calls on the 1.3M-tri walker run past the 10-min limit);
        Blender fighter run 5 timed out with lod0 the wrong size.
      - A run that times out has no cost line from Claude; MT5 estimates it
        from its tokens.
      - Two check bugs found and fixed, then only the checks were re-run:
        PyYAML read the crate volume `4.39e6` as a string (all 10 crate
        checks crashed); Blender's glTF import adds a hidden Icosphere as
        the bone display shape, which the rig check called a stray object
        (all 10 rigs, and the BoneDry smoke "failure", were this).
      - AI judge: all 48 sheets scored (the 2 runs with no output have
        none), kept in `blind/<task>/ai_scores.json` and not shown until
        Dan has judged.
- [x] MT5. **Dan judges.** Done 2026-12-17: `judge_page.py` builds the
      blind page and the reveal; Dan's scores in `dan_scores.json`; results
      in `BUILD_PLAN.md`. Dan's verdict still to come.
      Original step: A static page `.ai/trials/mesh-tools/judge.html`
      (made by the harness, opened in the hub's browser pane): for each
      task, every run's contact sheet (and, for BoneDry, the two clips as
      frame strips) labelled only A/B, with 1-5 score boxes and a note
      field. **Copy scores** puts JSON on the clipboard; Dan pastes it in
      chat. Only then the page shows **Reveal**, and the report:
      - Quality: shared-check pass rate, AI judge score, Dan's score,
        per arm.
      - Speed: median wall, model and tool time per arm.
      - Tokens: median create tokens, verify tokens, total and cost per
        arm.
      Results and verdict go into `BUILD_PLAN.md` beside the Sculta trial.
      **Stop here: Dan decides** which tools get integrated (MT6) and which
      are removed (delete the capability entry and the tools folder).
- [x] MT6. **Integrate the winners.** Done 2026-12-17. Dan picked Sculta
      and Hullyeah ("both modes"); BoneDry removed (capability entry and
      `C:/AI/hub-tools/bonedry`). Sculta was already integrated (SC1-SC5) and
      is on 0.4.7. Hullyeah, as built (`app/tools/hullyeah.py`): the hub runs
      a fixed recipe, no agent writes its scripts, so no `guide()`.
      - `mode=full` (raw mesh -> game model, about 10 s for 200k tris):
        weld, repair, prune, fix normals, voxel remesh, decimate, UV pack,
        bake, LODs 1/2 and 1/4, convex hulls (UCX_), one GLB + preview.
        No keep_largest: it would drop a model's separate parts.
      - `mode=collision`: hulls only, in `<name>_collision.glb` beside a
        finished model. Hullyeah can't read a texture embedded in another
        program's GLB (UVs kept, image dropped), so this mode makes no LODs.
      - Size cap `max_input_tris: 200000` in capabilities.yaml, read with
        `hullyeah inspect` before anything runs; bigger meshes are refused
        and mesh_finish named. model3d's raw meshes (about 2.4M) are over it,
        so the planner recipe adds `hullyeah mode=collision` after
        mesh_finish for 3D games.
      - Offered in `types/game.yaml`; `can_drive` widened; tests in
        `tests/test_hullyeah.py` (fakes, plus two real-binary tests that skip
        without it).
      Original step:
      `app/tools/hullyeah.py` / `app/tools/bonedry.py` (Tool subclass, one
      `name=value` per parameter, output folders by project type:
      `assets/models/`, `assets/previews/`, collision hulls beside the
      model), `guide()` reading the installed SKILL.md in place, offered
      in `types/game.yaml`, a planner recipe (e.g. `model3d` -> `hullyeah`
      -> `bonedry` -> `sprites`), `can_drive` widened, a test file each
      (fakes, plus one real-binary test that skips without it).
- [x] MT7. `ARCHITECTURE.md`, `BUILD_PLAN.md` and the `CLAUDE.md` scope line
      updated, `ak-test`, `ak-review`.
      Done 2026-12-17: docs updated; `ak-test` 2017+ passed on the final
      state; `ak-review` (Codex, 2 rounds, `.ai/reviews/mt7-round*.md`):
      round 1 1 HIGH 6 MED, round 2 1 HIGH 2 MED, all fixed and tested, not
      re-reviewed (2-round rule). Skipped LOW (both rounds): the trial's own
      tests sit outside `tests/`, so ak-test doesn't run them; kept apart
      on purpose (trial-only code), README says how to run them.

## Not in this plan

- **Later, re-evaluate (Dan, 2026-12-16):** Jolteon (headless renderer)
  and RootCause (procedural trees, terrain, biomes), same org. Not now:
  Jolteon overlaps the previews Sculta and Blender already make and has no
  release yet; RootCause is a week old with no release. Neither shows a
  licence on GitHub. Note: the npm package `jolteon` belongs to someone else, never
  install it. Noted in `BUILD_PLAN.md` "To try".
- Sculta's, Hullyeah's and BoneDry's own MCP servers: agents use the hub's
  tools instead.
- Tools-panel install (SC6 and the same for these two): still waits for Dan.
- The wrong-nebula `planner` gateway that chains all their tools: the hub's
  own planner recipe does that job.
