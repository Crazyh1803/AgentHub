# Hub revamp: from a pile of good features to one solid application

Asked by Dan 2026-12-19. Written by Claude Code. Built one step at
a time; the ticks below show how far.

## The short version

The ideas in the Hub are sound: plain files, deletable modules, approval before
spending, one revertible commit per run. What holds it back is that features
arrived faster than the base under them grew. The next stretch should mostly
consolidate, not add.

Five problems matter most:

1. It exists to save tokens, but can't show that it does.
2. Your work history has no backup in the Hub, and a run can't be stopped.
3. No screen answers "what needs me now?"
4. One 6,052-line file holds most of the behaviour, so each change gets riskier.
5. Pages carry everything at once, and get heavier with every run.

## What I found

Measured on the live hub and the `feat/social-pipeline` checkout, 2026-12-19.

| Area | Evidence |
|---|---|
| Token record | 0 of 430 Claude runs and 0 of 186 Codex runs have token counts. All 174 Gemini runs do. `app/adapters/claude_code.py` and `codex.py` never set them. |
| Claude gauge | Shows `[unknown]` and a row of question marks; its last quota reading is out of date. |
| Outcomes | 969 runs: 909 done, 45 failed, 15 asked questions. "Done" means exit code 0, not that you accepted the result. |
| Stopping | A plan's Stop lets the current step finish. A single run has no stop button. Codex and Gemini runs average about 7 minutes. |
| Hub closes mid-run | The run is marked failed at next start; nothing resumes it. |
| Database | 117 MB, nearly all `diff` (60M characters) and `stderr` (51M). The two largest runs hold about 28M. |
| Backups | No backup code in `app/`. No schema version; columns are added one by one at startup. |
| Project page | Gagaball: 1.6 MB of HTML, 33,107 elements. All 4,628 assets and 312 runs load into hidden tabs. |
| Run list | The query reads every run's full output and diff, then shows six small columns. |
| Run page | Run 1004 is 1.7 MB, with the folded details loaded up front. |
| Code | `app/main.py`: 6,052 of 28,273 lines, 121 routes, 152 places that open the database. The social pipeline alone is about 1,200 lines of it, so it isn't deletable as the rules ask. |
| Tests | 1,941 tests, a real strength. But no CI, and the run page itself quotes about 20 minutes. 25 test files use `app.main` directly. |
| Diagnostics | 112 `print` calls; only one module uses logging. 60 broad exception handlers. |
| Settings | The app saves choices into git-tracked files. `settings.yaml` now has your private Tailscale address as an uncommitted change, one commit away from GitHub. |
| Releases | This branch is 49 commits ahead of `main`, and the live hub runs from a feature branch. There are no version tags. 70 of 75 local branches are already merged into `main`. |
| Documents | `CLAUDE.md` points to `SPEC.md`, which doesn't exist. The README says "This is v0.1". `ARCHITECTURE.md` is 3,952 lines. |
| Visual design | Gauges need sideways scrolling at 1440 px. White scrollbars on the black theme. The Squirrel button is cut off on a phone. 12 font sizes, about 20 spacing values. |
| Finding things | No search over 24 projects, 969 runs or 11,509 assets. |

Both themes' text, muted and accent colours pass WCAG AA contrast on panels, so
colour is not the problem. Layout, density and hierarchy are.

## Suggestions

**Product**
- S1. Record tokens for every run, then show cost per project and per accepted result.
- S2. Let you mark a result accepted or rejected, so "done" means something and routing can learn from it.
- S3. A single "Needs you" inbox: questions, checks, failures, plans to approve, posts to OK.
- S4. Search across projects, runs, plans and files, with a Ctrl+K palette.
- S5. A feature review: keep, fold away or remove, based on use.

**Design**
- S6. A clear page order: what needs you, what is running, then everything else.
- S7. A small design system: type, spacing, buttons, status chips, empty and error states.
- S8. Gauges reduced to one line per agent, with detail on demand.
- S9. Board cards that show state first, with move and open actions in a menu.
- S10. One plain vocabulary. "Parking lot" currently means a sidebar, a bucket and a button.
- S11. Phone layouts designed for approving and replying, not shrunk desktop pages.

**Engineering**
- S12. Nightly and pre-upgrade backups with a tested restore.
- S13. Split `main.py` into one route file per feature.
- S14. One run engine that owns queue, start, cancel, timeout and recovery.
- S15. Numbered schema migrations, and large logs moved out of the main tables.
- S16. Load tabs, logs and diffs only when opened; page long lists.
- S17. Structured logs and a Diagnostics page.
- S18. Personal settings in git-ignored local files.

**Process**
- S19. CI on every pull request, with a fast test set for daily work.
- S20. Releases: `main` always works, versions are tagged, and the hub you use runs a release.
- S21. Short current documents, with history moved to an archive.

## Phases

Each step is one small branch: tests, review, then your OK. A phase ends when its
"done when" holds, not on a date. Sizes are relative: S, M, L.

### Phase 0: Make it safe (first)
Goal: nothing can be lost, and there is a known good version to return to.

- [x] RV1 (S). Move personal values (`hub_url`, theme, report style) to git-ignored `*.local.yaml` files. Do this before the next commit of `config/settings.yaml`.
- [x] RV2 (S). Backup of `hub.db` and local config, daily and before each upgrade, using SQLite's own backup call. Keep 14. Add Restore, and test it.
- [x] RV3 (M). Land `feat/social-pipeline` on `main`, tag the version, run your daily hub from that tag. List merged branches for your OK before deleting any.
- [x] RV4 (M). CI on Windows for every pull request. Split tests into fast (every change) and full (before merge).
- [x] RV5 (S). Fix the documents: `SPEC.md` link, README version, stale checkboxes such as GH1 and GH2.

**Done when:** a restore from backup works on a throwaway hub, CI blocks a broken
pull request, and `main` is what you run.

### Phase 1: Make it honest and controllable
Goal: the Hub proves its value, and you can always stop it.

- [x] RV6 (M). Tokens for Claude and Codex, from their machine-readable output. Show "unknown" when missing, never zero.
- [x] RV7 (M). Stop button on every run. `ProcessTree` in `app/procs.py` already ends a program and its children on timeout; reuse it. Partial changes stay as one revertible commit.
- [x] RV8 (S). Accept / Reject on a result, with an optional reason. Stored on the run, so no sixth concept.
- [x] RV9 (M). A Value page: tokens per project, per agent and per accepted result; failure and redo rates.
- [x] RV10 (S). Fix the Claude gauge, or show a plain "no reading since 15:14" with a Refresh button.

**Done when:** every new agent run has tokens or a stated reason, and Stop ends a
real run and everything it started.

### Phase 2: Make it quick
Goal: size of history no longer affects speed.

- [x] RV11 (S). Run lists read only the columns they show.
- [x] RV12 (M). Tabs, logs, diffs and asset folders load when opened. Long lists are paged.
- [x] RV13 (M). Numbered migrations, each taking a backup first. Move output and diffs to their own table or compressed files; limit oversized diffs, with a note of what was cut.
- [x] RV14 (S). Real logging with run ids, rotating files, and a Diagnostics page with "Copy report".

**Done when:** the Gagaball page is under 150 KB and 2,000 elements at first load,
and the database is under 30 MB with no history lost.

### Phase 3: Make it easy to change
Goal: a feature can be changed or deleted without touching the rest.

- [x] RV15 (L). Split `main.py` by feature: social, plans, git, hub maintenance, runs, projects, settings. One move per pull request, no behaviour change. Social goes first; it is the largest and most separate. Done 2026-12-21: `main.py` 6,334 → about 210 lines; ten route modules in `app/routes/`, `core.py`, `engine.py`, `phone_view.py`.
- [ ] RV16 (L). One run engine. Queue, start, cancel, recover and announce in one place, used by tasks, plans, pipelines, social and the phone. Partly done 2026-12-21: starting runs is one module (`app/engine.py`), but social and planning still call `execute_run` themselves.
- [x] RV17 (M). After a restart, offer "Run again" for cut-off work. Never restart paid work by itself. Done 2026-12-21.
- [x] RV18 (S). A test that removes each optional module and checks the Hub still starts. Done 2026-12-21: `tests/test_optional_modules.py`.
- [x] RV19 (S). `ARCHITECTURE.md` down to about 400 lines of current structure. One page per feature; dated decisions go to an archive. Done 2026-12-21: 36 pages in `docs/features/`, decisions in `docs/archive/decisions.md`.

**Done when:** `main.py` is under 400 lines, and deleting the social module leaves
a working hub.

### Phase 4: Make it feel designed
Goal: open the Hub and know what to do within five seconds.

- [x] RV20 (M). Mockups first: Home, Project, Run, Plan and phone, in both themes. You pick before any code. Done 2026-12-21: `.ai/mockups/rv20.html`. Dan picked direction A (Inbox: one column, what needs you first, each with its action) for every page.
- [x] RV21 (M). Design system in `base.css`: 5 text sizes, 6 spacing steps, shared buttons, chips, empty and error states. A style page shows them all. Done 2026-12-21: `/style`; body text stays 16px, spacing tops out at 32px.
- [x] RV22 (L). New Home: Needs you, Running now, Workbench, Live. Compact gauges. Done 2026-12-21: `app/inbox.py`; results listed 3 days, cut-off runs 7; plans read from Workbench, Live and standing projects.
- [x] RV23 (M). New Project page: current state and next action on top; one box to ask for work, with plan or single task as a choice. Done 2026-12-21: state and what needs Dan on top; one Ask for work box, a task needs no title.
- [x] RV24 (M). Run and plan pages: result, evidence, decision. Accept, ask for changes and revert sit together. Done 2026-12-21: a decision bar on runs; Revert (`app/revert.py`) commits under git's lock; a plan's decision sits by its status.
- [x] RV25 (M). Search and Ctrl+K. Done 2026-12-21: `app/search.py`, `/search` and the Ctrl+K palette; database only.
- [x] RV26 (M). Phone views for inbox, approve, reply and stop. Keyboard and screen-reader pass. Done 2026-12-21: 44px targets on phones, a skip link, a clear focus ring; checked in a browser at 375px and by keyboard. The five-jobs check is Dan's.

**Done when:** you complete five common jobs on desktop and phone without help or
sideways scrolling: park an idea, approve a plan, answer a question, accept a
result, find an old run.

### Phase 5: Make it smart
Goal: use the record from Phase 1 to spend less. It needs some weeks of data first.

- [ ] RV27 (M). Routing suggestions from real results: "Codex is accepted more often here, for fewer tokens". Suggest first; automatic only if you say so.
- [ ] RV28 (S). Budgets per project and per plan, with a pause when one is reached.
- [ ] RV29 (S). An estimate before approval, from similar past steps.
- [ ] RV30 (S). Weekly review: what shipped, what it cost, what stalled, what to drop.

**Done when:** tokens per accepted result fall, measured against the first month of
Phase 1 data.

## Order and reasons

- Phase 0 comes first because the later phases change the database and move code.
- RV6 and RV8 come early because Phase 5 is only as good as the data collected by then.
- Phase 2 comes before the redesign so new screens start from light pages.
- RV20 (mockups) can run alongside Phase 3; it touches no code.
- Phases 3 and 4 otherwise stay apart: moving code and redesigning it at once hides bugs.

## What I would not do

- No rewrite, no React, no build step. The current stack is enough for all of this.
- No user accounts, cloud hosting or plugin store. It is a one-person tool.
- No sixth concept. The inbox and Value page are views over Tasks and Runs.
- No new tools, agents or project types until Phase 2 is done, bug fixes aside.

## Decisions for Dan

1. Pause new features until Phase 2 is done? Recommended: yes.
2. Which theme leads the redesign? Recommended: design in `comfy`, then fit `hackers`.
3. How long to keep full logs? Recommended: 90 days, then keep only summary and diff.
