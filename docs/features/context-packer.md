# Context packer (where the token savings come from)

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

The brief is plain markdown, under a size budget set per agent:

1. Task title and description
   *(added)* 1b. For a follow-up: the earlier runs in its thread
2. Project summary from `project.yaml` (type, goal, stack, conventions)
3. First 10 lines of `decisions.md` (the file is newest-first; decision 8)
4. Contents of files the task names, or the asset index entries for them
   *(added)* 4b. The project type's `checklist:`, with a line asking the agent
   to do the checks that apply and say in its report which it did and which it
   couldn't. Agent tasks and agent plan steps get it; Qwen steps don't (they
   only write text). Left out when the type has no checklist.
   *(added, SC4)* 4a. Tool guides, before the checklist: for each of the
   project type's tools that the task names as a word (`sculta`,
   `sculta/part.sculta`) and that has a guide (`Tool.guide()`), how to write
   its input. `app.tools.tool_guides()` picks them; agent tasks and agent
   plan steps get them, Qwen doesn't. Over budget, the largest guide is left
   out last of all (after decisions), with a line saying so.
5. Output rules: what to change, what not to touch, how to report back

The agent can still explore, but it starts already knowing the project.

*(added)* How the packer works in v0.1 (`app/packer.py`):

- `build_brief(title, description, folder, assets, budget)` reads only files
  in the project folder plus the asset index rows it is given; it never
  touches the database. It returns the text, the budget, the files inlined
  and a list of what was cut.
- A task "names" a file when a path from the asset index appears in its title
  or description (either slash style, any case, not as part of a longer
  path). Text files (`code`, `doc`, `data`) are inlined in a code fence;
  anything else, or a file that cannot be read, gets its index entry (path,
  type, size, tags). A file that is not in the index yet is not found, so
  Rescan first.
- "Lines" of `decisions.md` are its non-blank lines.
- The budget is `brief_budget_chars` in the agent's `capabilities.yaml`
  entry, default 24000. Cuts follow decision 13. The task, the checklist and
  the output rules are never cut, so a very long task can still be over budget; the
  preview says so.
- The output rules are one fixed block of text at the top of the module.
- Preview: the project page has a "Brief preview" panel (title, description,
  agent). `POST /projects/<id>/brief` packs the brief and shows it with its
  size against the budget. Nothing is stored or sent; step 8 turns this into
  the task form.
- *(added)* Follow-ups. A finished run's page has a "Follow up" button
  (`/projects/<id>?follow=<run id>`) that opens the task form linked to that
  run, with its title, type, agent and model filled in. The task stores
  `follows_run_id`, so runs form a thread; it is still one Task and one Run,
  not a new concept. `thread_for()` in `app/runs.py` collects the run and
  those it follows, at most `THREAD_RUNS` (3, in `app/main.py`), oldest
  first, and the packer adds them under "Earlier in this thread" after the
  task: what each was asked, its agent, model and result, the files it
  changed, and the last 4000 characters of its report. File contents are not
  resent; they are in the folder already. Over budget, earlier reports are
  left out oldest first (after file contents, before decisions), never the
  latest. A follow-up must name a run of the same project. This is cheaper
  than resuming the CLI's own session, which would resend the whole
  conversation.
- *(added, v0.4, Dan 2026-11-30)* Plan steps. An agent step of a plan
  gets the plan's last two runs (`PLAN_THREAD_RUNS`, via the run each step
  follows) as its thread, so it knows what the steps just before it asked,
  changed and reported. Before this, plan steps had no thread at all.
- *(added, v0.4)* `decisions.md` in two shapes. One decision per line works
  as before. A file of `## <title>` sections (how agents write it) gives one
  line per section, "<title>: <its first bullet>", at most 240 characters,
  newest first when every title starts with a date. A top `# Decisions`
  heading is skipped. "Lines" in the cut rules mean these entries.
- *(added, v0.4)* Project state. `STATE.md` at the project root (template
  in `app/state.py`: Where things stand, Works, Broken or unfinished, Next,
  Watch out for, Recent runs). New and imported projects get it at once;
  older projects get it on their next run. The packer adds its sections
  that have something in them as "Project state (from STATE.md)", after the
  project summary, at most `STATE_CHARS` (4000, its start kept). Over
  budget it is cut to 1500 characters after earlier reports and before
  decisions. An output rule asks agents to update the sections above
  Recent runs, replacing stale lines and staying under 60 lines.
  `execute_run()` rewrites `## Recent runs` after every run (the last 8:
  number, title, agent, done or failed, up to 3 files), with no tokens.
  It does so after the diff is taken, so it never counts as a changed file,
  and it goes in the run's own commit.
