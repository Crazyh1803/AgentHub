# Conversational reports and questions first (Dan 2026-12-09; built, steps R1-R6)

## What Dan asked for
1. A setting to choose how a finished task or plan reports back:
   - **Detailed**: today's run page (agent, exit code, files, output, diff).
   - **Summary**: a short note in plain words: what was done, what Dan needs
     to do, what it recommends next. The details stay one click away.
2. The agent may **ask questions before it starts**: before a single task
   runs, and before a plan is written. Not per plan step: a plan asks once at
   the start and reports once at the end.

Still five concepts: questions and summaries are files and fields on runs,
not a new kind of thing.

## How it would work

### Setting
`config/reports.yaml` (read at each use, no restart), shown in Settings >
General as two controls:
- `style: detailed | summary` (default `detailed`, so nothing changes until
  Dan picks it).
- `ask_first: off | when_unclear` (default `off`).

### Questions first (`ask_first: when_unclear`)
Agents run headless (`claude -p`, `codex exec`), so a "question" is a run
that ends early with a fixed block instead of doing the work:

- The brief gains one rule: "If something you need to decide is genuinely
  unclear, do not start. Reply only with a `QUESTIONS` block of at most 3
  short questions. Otherwise do the work."
- `runs.execute_run()` spots the block, marks the run `questions` (not
  `failed`), and commits nothing but the run record.
- The run page (and the phone message) shows the questions with one answer
  box. Sending the answers starts a new run that follows it (the existing
  `follows_run_id` thread), with the questions and answers in the brief and
  the ask rule removed, so it asks at most once.
- **Plans:** the planner brief gets the same rule; `save_new_plan()` accepts
  `{"questions": [...]}` instead of steps. Answering re-runs the planner with
  the answers. Steps never ask.

### Summary (`style: summary`)
- **Single task:** the brief asks the agent to end with a `SUMMARY` block in
  three short parts: *Done*, *Needs you*, *Next*. The agent knows best what it
  did, and it costs no extra call. The hub saves it on the run; the run page
  shows it on top, with "Details" (today's page) folded underneath.
  A tool run (no agent) or a run with no block falls back to today's page.
- **Plan:** when the plan settles, one short run on a cheap model
  (like `tool_research.model: sonnet`) reads the steps' summaries and
  results and writes one plan summary in the same three parts. The plan page
  shows it on top.
- **Reply:** under each summary, a reply box that starts a follow-up task
  (the existing Follow up), so it reads as a conversation.
- **Phone and breadcrumb:** in summary mode the Telegram message and the
  board's auto breadcrumb use the summary's *Needs you* / *Next* lines.

## Steps (one review stop after each)
- R1 Setting file + Settings controls. Tests: defaults, bad values.
- R2 Summary for single tasks: brief rule, parse block, run page. Tests: parser.
- R3 Questions for single tasks: brief rule, `questions` status, answer form,
  follow-up run. Tests: parser, status, ask-once.
- R4 Questions for plans: planner rule, `save_new_plan()` questions, answer
  and re-plan. Tests.
- R5 Plan summary at settle + plan page. Tests.
- R6 Phone and breadcrumb use the summary. Tests.
- ARCHITECTURE.md updated in each step.

## Decided (Dan, 2026-12-09)
- The agent writes its own summary in the same run (no extra call).
- Questions only when unclear, at most 3, asked once.
- Details folded under the summary on the same page.
- Phone messages and the board breadcrumb use the summary too.
