# Mesh-tools trial harness (MT3, `.ai/plans/mesh-tools.md`)

Sculta, Hullyeah and BoneDry each against Blender, on quality, speed and
tokens. Tasks, model and limits: `tasks.yaml`. Run from the repo root with
the hub's venv:

    .venv/Scripts/python .ai/trials/mesh-tools/trial.py prep
    .venv/Scripts/python .ai/trials/mesh-tools/trial.py run bracket sculta      # 5 runs
    .venv/Scripts/python .ai/trials/mesh-tools/trial.py check bracket-sculta-01 # redo a check
    .venv/Scripts/python .ai/trials/mesh-tools/judge_ai.py blind bracket
    .venv/Scripts/python .ai/trials/mesh-tools/judge_ai.py score bracket
    .venv/Scripts/python -m pytest .ai/trials/mesh-tools/test_trial.py -q

| File | Job |
|---|---|
| `trial.py` | runs one agent per run in `<temp>/mesh-trials/<run>`, outside the repo; copies its files to `runs/<run>/` |
| `shim.py` | stands in for the arm's one allowed command on PATH; times it (and Blender's wait for the heavy-job lock) into `tools.jsonl` |
| `metrics.py` | wall, model and tool time; create vs verify tokens; cost split (estimate) |
| `prep_blender.py` | input samples for the shape checks; `fighter_20k.glb` for the rig task |
| `check_blender.py` | the shared pass/fail check and the contact sheet, the same for both arms |
| `judge_ai.py` | blind A/B codes per task and the AI judge |
| `briefs/`, `guides/blender.md` | the task text; Blender's guide (the other tools' guides are read from their installs) |

Per run (`runs/<run>/`): `prompt.md`, `stream.jsonl`, `tools.jsonl`,
`metrics.json` (with the check), `check.json`, `sheet.png`, `work/` (what
the agent made). `runs/`, `inputs/` and `blind/` are git-ignored; BoneDry's
SKILL.md reaches only `runs/*/prompt.md`, never the repo.

The agent: `claude -p` with `--restricted --setting-sources "" --strict-mcp-config`
(no CLAUDE.md, settings or MCP servers; checked 2026-12-16), tools
Bash/Read/Write/Edit/Glob/Grep, and Bash allowed only for the arm's command.

Smoke runs use number 99 (`--first 99`) and are left out of the results.
