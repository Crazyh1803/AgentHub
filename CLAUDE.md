# Agent Hub — rules for agents working in this repo

Read `Agent Hub — v0.1 Spec.md` (the original spec) before starting any task. `ARCHITECTURE.md` is the source of truth for structure; if code and that file disagree, stop and ask.

## Scope
- v0.1 is done. On 2026-11-23 Dan chose to start v0.2 before the two-week gate: usage gauges, quota-aware routing and the local Qwen/Ollama worker. On 2026-11-26 Dan started v0.3, built in the order of `BUILD_PLAN.md`. On 2026-12-07 Dan added phone access (Tailscale + a Telegram bot, steps PA1-PA8, `.ai/plans/phone-access.md`). On 2026-12-08 Dan added the workbench home board (steps W1-W5, `.ai/plans/workbench-home.md`). On 2026-12-10 Dan added Sculta, a small 3D modeller for exact-size parts beside Blender (steps SC1-SC5, `.ai/plans/sculta-tool.md`). On 2026-12-15 Dan added step checks: a plan stops after a marked step for his OK or changes (steps CK1-CK5, `.ai/plans/step-checks.md`). Later that day Dan added image picks: pick one picture at a check, image steps stop for a check, and ComfyUI can start from a picture (steps IP1-IP4, `.ai/plans/image-picks.md`). On 2026-12-16 Dan added mesh tools: Sculta 0.4.7, Hullyeah and BoneDry trialled against Blender with Dan as a blind judge, and on 2026-12-17 he kept Sculta and Hullyeah and dropped BoneDry (steps MT1-MT7, `.ai/plans/mesh-tools.md`). On 2026-12-17 Dan added the social pipeline: trends, weekly scripts, create, preview and approve, then post, for both Digital Dan videos and carousels (steps SP1-SP8, `.ai/plans/social-pipeline.md`). On 2026-12-24 Dan added picture makers: a ComfyUI edit model, agents that draw, and a better try without a prompt from him (steps PM1-PM3, `.ai/plans/picture-makers.md`). On 2026-12-19 Dan asked for the hub revamp, built one step at a time when he says so (steps RV1-RV30, `.ai/plans/hub-revamp.md`). Grok and the "later" items are still out, even if they seem easy.
- Five concepts only: Project, Project Type, Agent, Task, Run. Do not add a sixth without asking.

## Stack (do not change without asking)
- Python 3.12, FastAPI, SQLite
- Plain HTML/CSS + htmx or Alpine.js. No React, no build step.
- Agents run as subprocesses (`claude -p`, `codex exec`). Never import their code.
- Windows 11 first: use `pathlib`, no hardcoded paths, no bash-only scripts.

## Rules
- No hardcoded paths, accounts or keys. Everything goes in `config/`.
- Every module must be deletable without breaking the core.
- Themes are CSS-variable files only. UI code uses the variables, never raw colours.
  - Optional colour reference: `config/palettes/wada.yaml` (local only, git-ignored, may be missing) holds 348 numbered colour combinations. Consult it when asked, or when you want ideas for a palette. It is one input, not the rule: choose colours by the theme's purpose, readability and WCAG contrast first, and say which combination number you drew from, if any.
- Keep files small and readable. Prefer boring code over clever code.
- Write a short test for each piece of core logic (packer, router, project creation).
- Update `ARCHITECTURE.md` in the same change as any structural change.

## Working style
- Work in small steps. After each step: run the tests, show what changed, and stop for review.
- If a requirement is unclear, ask instead of guessing.
