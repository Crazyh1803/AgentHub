# Project state file (STATE.md): design sketch

Status: done 2026-11-30 (branch feat/v0.4-project-state). STATE.md is cut after earlier reports, not before them.

## The problem, from Super Sammy plan 94

1. **Plan steps start blind.** `_prepare_step()` calls `build_brief(..., thread=())`,
   so step 12 got the task, `project.yaml` and `decisions.md`, and nothing about
   what steps 5-11 did or said. The only way it learned what came before was by
   reading files. Run 110's brief is 28 lines.
2. **`decisions.md` is read badly.** The packer takes its first 10 non-blank lines,
   expecting one decision per line, newest first. Agents wrote it as a `# Decisions`
   heading plus a dated section of bullets, so briefs get the heading and a
   sentence cut in half.
3. **Nothing holds "where things stand".** Decisions record *why*. Nobody records
   *what works now, what is broken, what is next, what to watch out for*.

## Proposal

### A. `STATE.md` at the project root

A short living document, at most about 60 lines / 4,000 characters:

```markdown
# State
<!-- Kept by the agents and the hub. Short: replace, don't append. -->

## Where things stand
## Works
## Broken or unfinished
## Next
## Watch out for

## Recent runs            <!-- the hub writes this part; agents leave it alone -->
- #110 step 12 Object detail pass: gemini, done; world/level1.tscn, ...
```

- **Created** with every new project (and added on import), like `decisions.md`.
- **Packed** into every brief as `## Project state`, right after `## Project`.
  It has a fixed size cap: over the cap it is cut at the end with a marker. When the
  whole brief is over budget, it is cut after file contents and before earlier reports.
- **Agents update it.** One added output rule: "If this run changed where the
  project stands, update the sections above Recent runs in `STATE.md`. Replace
  stale lines, keep it under 60 lines." That costs a few hundred tokens per run,
  and only when something changed.
- **The hub writes `## Recent runs`** after each run with no tokens: the last 8 runs
  (number, title, agent, done/failed, the first few files changed). That way the
  state is never fully stale, even if an agent ignores the rule.
- **Qwen is not involved.** Running it after every run would take the GPU lock
  between plan steps, and its summaries are weaker than the agent's own.

### B. Plan steps get the previous step

Pass `thread_for(conn, plan["last_run_id"], limit=2)` to agent steps, so a step
sees the last two runs' requests, files and report endings. This reuses the
existing follow-up machinery, and the existing `brief_budget_chars` budget still applies.

### C. Fix `decisions.md` reading

Read it by sections: a `## <date>: <title>` heading counts as one decision, and
the brief lists the newest 5 titles plus the first bullet of each. Plain
one-line decisions keep working.

## Files

| File | Change |
|---|---|
| `app/packer.py` | `## Project state` section, cap and cut order; section-aware decisions |
| `app/projects.py` | create/import `STATE.md` |
| `app/runs.py` | after a run, rewrite the `## Recent runs` part (no tokens) |
| `app/main.py` | plan steps pass a thread |
| `ARCHITECTURE.md` | packer section, project folder layout |
| tests | packer, projects, runs |

## Order (small steps, each tested and reviewed)

1. B: plan steps get the previous step. Smallest change, and it is what step 12 needed.
2. C: decisions read by sections.
3. A: STATE.md created, packed, and the hub's Recent runs.
4. A: the output rule asking agents to update it. Then watch 2-3 plans.

## Open questions

- Location: project root (seen first, next to `decisions.md`) or `notes/STATE.md`?
- Existing projects: create STATE.md the first time each one runs, or never (new projects only)?
- Should the update rule apply to Gemini and Codex too, or only to the agent that did
  most of the plan? Recommendation: all agents, since any of them may take a step now.
