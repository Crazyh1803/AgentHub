# Router

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

(added)

`app/router.py` picks the agent for a task. `pick_agent(task_agent,
task_type, project_type, routing, health)` is a pure function; it returns the
agent, the reason, and who was skipped and why (for the UI and the run log).

- Candidates, in order (decision 10): the agent set on the task (unless
  `auto`), the project type's `default_agents[task_type]`, `defaults` in
  `routing.yaml`, then `fallback` in `routing.yaml` in the order listed.
- The first candidate that has an adapter and passed the health check wins.
  One that is unavailable, or that has no adapter (`comfyui`), is skipped. An agent chosen on the task falls back like any
  other when it is unavailable.
- If nothing is available the agent is `None`; the caller must not start a
  run.
- The router does not read `capabilities.yaml` in v0.1: health comes from
  the adapters' `available()` and there is no quota-aware routing until v0.2.
  (The spec's layout comment said it reads both files.)
- *(added, v0.2 step 3)* Quota-aware: `pick_agent(..., health, quota)`
  takes each agent's fullest usage window (`main._quota()`, from the usage
  readings, agents with a known percent only). When picking automatically,
  an available agent past `1 - quota_reserve` (`routing.yaml`, default 0.1,
  so 90%) is skipped with "has N% of its <window> quota used". If every
  available agent is past it, the least used one still runs, so a nearly
  full quota never blocks work by itself. An agent chosen on the task always
  runs; the reason says it is low. The router still never reads usage
  itself: the caller passes it in, so it stays a pure function.
- *(changed, v0.4 W1, Dan 2026-11-27: "most quota left")* The candidate
  list above is now a set to choose from, not a queue. An agent chosen on
  the task still runs first when it is available. Otherwise every available
  candidate under the reserve gets a score: its fullest window's fraction
  used (`UNKNOWN_USED`, 0.5, when not known) plus `plan_spread`
  (`routing.yaml`, default 0.05) for each step of the same plan it already
  ran (`given`, from `main._plan_agents()`). The lowest score wins; ties go
  to the candidate order, and when every score is equal the reason is the
  old one ("default for code tasks in the game type"). Otherwise the reason
  ranks them: "most quota left: gemini 20%, codex ~50% (unknown) +1 step in
  this plan". The spread keeps a fast plan from piling onto one agent while
  the gauges catch up. Seen before the change: plan 30 in the Test project
  gave all 7 code steps to Codex.
- *(added, v0.4, Dan 2026-11-29: "resting")* The gauges can lag or not know
  a quota. When a run fails and its output says the agent is out of usage
  (`limits.hit_limit()`, a short list of the CLIs' messages), the agent
  rests for `rest_minutes` (`routing.yaml`, default 60): `pick_agent(...,
  resting=)` passes it over with "hit its usage limit, resting until
  14:40". Unlike the reserve there is no last resort; an agent chosen on
  the task still runs. Resting lives in memory (`app/limits.py`), so a
  restart forgets it. Both single runs (`_run_and_rescan`) and plan steps
  (`plans.rest_if_limited()`) set it. Seen before the change: plan 94 in
  Super Sammy sent step 12 to an out-of-usage Claude three times.
- *(added, Dan 2026-12-01)* Single tasks get the same way out. The run page
  of an agent run that failed with a usage-limit reply (`_limited()`) says
  so and shows "Retry with <agent>" for each agent that is up, not resting
  and not Ollama (`_retry_agents()`). The buttons post the task's title,
  description, type and thread to `POST /projects/<id>/tasks`, so a retry
  is an ordinary new task. Once a later run in the project has the same
  title and description (`runs.retried_as()`: a retry, or a plan step
  re-routed), the page links to it instead. A follow-up of a run whose
  agent is resting starts with the agent set to auto and says why.
