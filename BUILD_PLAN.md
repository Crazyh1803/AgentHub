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
- Closing the browser tab should stop the server; the server side is
  proven, the browser side still needs one try in a real browser.
- `CLAUDE.md` refers to `SPEC.md`, but the file is named
  `Agent Hub — v0.1 Spec.md`.
