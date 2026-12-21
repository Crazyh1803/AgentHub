# Adapter interface (the only extension point in v0.1)

A feature page of [ARCHITECTURE.md](../../ARCHITECTURE.md): what is there now. Dated decisions are in [the archive](../archive/decisions.md).

```python
class Adapter:
    name: str

    def available(self) -> bool:
        """Run the CLI's login check; False if missing, failing or logged out."""

    def run(self, brief: str, workdir: Path) -> RunResult:
        """Send the brief headless, wait, return output + exit code."""
```

`usage()` is not part of the v0.1 interface; it comes back in v0.2 (decision 9).

```python
@dataclass(kw_only=True)
class RunResult:
    run_id: int | None = None       # filled in by the hub
    agent: str
    task_id: int | None = None      # filled in by the hub
    started_at: datetime
    finished_at: datetime
    duration_s: float
    exit_code: int
    stdout: str
    stderr: str
    brief_path: Path | None = None  # filled in by the hub
    diff: str = ""                  # filled in by the hub
    files_changed: list[str]        # filled in by the hub
    tokens_in: int | None = None
    tokens_out: int | None = None
    tokens_cached: int | None = None    # (added, RV6) the cached part of tokens_in
```

*(added)* How adapters work in v0.1:

- `run(brief, workdir)` only knows the brief and the folder, so it fills in
  the agent, times, exit code and output. The hub adds the ids, brief path
  and diff when it records the run.
- The shared logic lives in `base.py`. A provider file only sets `name`,
  `executable`, `run_args` and, if the CLI needs a marker after its options,
  `stdin_args`. `app/adapters/__init__.py` discovers every
  `Adapter` subclass in the folder, so adding or deleting a file is enough.
- The executable is resolved with `shutil.which`, args are a list,
  `shell=False`, and the brief is always written to the CLI's stdin.
  Claude Code: `claude -p --permission-mode acceptEdits --output-format json`.
  Codex: `codex exec --sandbox workspace-write --json -` (`--full-auto` is gone from
  codex-cli 0.166). OpenCode *(added, OC2)*: `opencode run --standalone
  --auto --format json --archived --model ollama/<model>`; no tool's
  `can_drive` names it, so it gets no Agent tools.
- `run()` never raises for a missing CLI or a timeout: it returns exit code
  127 (not found) or 124 (timed out) with the reason in `stderr`. On a
  timeout the output and log the CLI wrote before it was stopped are kept.
  A timeout stops the whole process tree, not just the CLI: on Windows the
  child runs in a Job Object (`ProcessTree` in `app/procs.py`), elsewhere in
  its own process group. The child starts suspended and runs only once it is
  in the job; if Windows refuses the job it is ended and the run fails to
  start (127). Grandchildren (npm, gradlew's java, an agent's
  tools) would otherwise hold the output pipes open and keep the run busy
  forever. The pipes are read until the deadline, then for a few seconds
  more after the stop. A run that ends normally leaves what it started
  running (a server it started on purpose, such as ollama).
- **Stop** *(RV7, 2026-12-20)*. `POST /runs/<id>/stop` (the run page's Stop,
  the plan page's Stop now) only sets a flag in `app/stopping.py`. The thread
  doing the run looks at it: while it waits for a program (every 0.25 s; then
  it ends the whole process tree, as at a timeout), for the local GPU lock, or for
  ComfyUI, where it takes its own job off the queue or interrupts it (since
  ComfyUI 0.3.57; older ones would end anyone's job, so there it goes on).
  A stop is only taken while the run goes. It ends the run as stopped, even if
  its program had just finished; one that comes during the final commit leaves
  the result as it is. Either way nothing that follows the run starts. A
  tool starts no further program, and a run not started yet never starts. The
  run ends with exit code 130 and its changes are committed as always, so
  reverting that one commit undoes them; an `index.lock` left by a git command
  that was cut off is removed first (`runs._free_index()`, after a
  timeout too), only while no git runs on the PC. A stopped run is nobody's
  failure: no automatic fix, no usage-limit rest, no report to Hub Maintenance. In a plan, `plans.stop_run()` also keeps
  the plan's thread from starting another step, fix or summary: the plan goes
  to `attention`, where Retry step and Carry on go on. A ComfyUI job an agent
  started by itself, and work a program handed to a service, go on.
- The time limit is `run_timeout_minutes` in the agent's `capabilities.yaml`
  entry, default 30. The hub sets it on a copy of the adapter for each run
  (`run_timeout_s()` in `app/adapters/__init__.py`), so the interface stays
  `run(brief, workdir)`.
- The model: the task form has a Model list that follows the Agent list
  (`GET /models?agent=<name>` swaps it in). Its choices are `models` in the
  agent's entry (`model_choices()`); its default is `model` (`run_model()`),
  and empty means the CLI's own default. With agent `auto` the list is off and
  each agent uses its default. A picked model must be in the list. If the
  router falls back to another agent, that agent uses its own default and the
  run notes why. When a model is set, `--model <name>` goes before
  `stdin_args`; the run row, run page and `runs/<id>.md` record it.
- OpenCode runs and model checks use environment variables to load the
  hub's permission config and disable project config, auto-updates and
  hosted free models. The adapter parses JSON events into reply text, token
  totals and retry or error messages. A successful run requires a stop event.
  *(OC4, 2026-12-15)* The run's tool calls go into its log (stderr, shown as
  "Errors and log"): one line each, tool, command or path (relative to the
  project when inside it) and the error if one failed, at most 40, before
  the retry/error notes so the log's end still says what went wrong.
- **Accept / Reject** *(RV8, 2026-12-20)*. `POST /runs/<id>/judge` keeps Dan's
  word on a result, with an optional reason, on the run (`runs.judge()`);
  Change takes it back. Only a run that ended with exit code 0 can be judged,
  not one that asked questions or a captured idea. It is a record only:
  Reject reverts nothing and starts nothing. An answer at a plan's check is
  the same word *(RV9, Dan 2026-12-20)*: Looks good or a pick accepts that
  run, Change it rejects it with his notes as the reason
  (`_judge_at_check()` in `app/main.py`).
- **Value page** *(RV9, 2026-12-20)*. `GET /value?days=7|30|90|0` shows, per
  project and per agent, the tokens, accepted and rejected results, tokens
  per accepted result, and failure and redo rates (`app/value.py`, a view
  over tasks and runs). Agents' finished runs only, no tools. Tokens per
  accepted result is the tokens of the judged runs over the accepted ones;
  runs without counts are left out of both and shown as unknown. Redone: a
  run that worked, with a later run of the same task (title and description)
  or plan step in its project; a reply is never one.
- **Tokens** *(RV6, 2026-12-20)*. Claude Code and Codex answer in JSON
  (`output_args`, apart from `run_args` because research and the social runs
  swap those). The adapter turns it back into the reply, so plans, questions
  and reports read what they always did, and fills in the counts. `tokens_in`
  is everything the model read, its cached part included; that part is also in
  `tokens_cached`. Claude's counts add up every model of the run
  (`modelUsage`). Codex's log is now short: its session id, its messages, its
  commands (output only for a failed one), changed files and errors, at most
  30,000 characters; the full transcript stays in Codex's own session files.
  Exit code 0 without Codex's closing event is a failure, as for Gemini.
  `app/tokens.py` words the counts for the run page, the run lists and
  `runs/<id>.md`. A missing count is "unknown" with the reason, never 0; a
  tool run shows none. Runs from before this stay unknown.
- The run log names the hub's own exit codes: 124 "timed out", 125 "hub
  error", 127 "CLI not found". Any other non-zero code is the agent's.
- Health: every adapter's `available()` runs at startup and the result is
  shown in the page header. "Recheck" runs the checks again without a
  restart. The check is each adapter's `check_args`, the CLI's
  own login check (`claude auth status`, `codex login status`), which fails
  when nobody is logged in, so a logged-out CLI shows as unavailable and
  routing falls back. `--version` would pass even then.

A new provider is one new file in `adapters/` plus one entry in `capabilities.yaml`. Nothing else changes.
