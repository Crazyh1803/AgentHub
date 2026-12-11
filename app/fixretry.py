"""Fix and retry (M1, Dan 2026-12-11, .ai/plans/self-maintenance.md).

A hub tool run that failed (a build, a model) goes to an agent as a
follow-up: the tool, its parameters and the end of its log. The agent fixes
the project; then the hub runs the same tool again with the same parameters,
as a follow-up of the fix. One thread: failed run -> Fix -> Retry -> Fix ...
Still five concepts: each step is an ordinary task and run.

Only the rules live here; app/main.py starts the runs. Deleting this file
and its route and button removes the feature.
"""

from app.tools.base import ParamError, parse_params

FIX_PREFIX = "Fix: "
RETRY_PREFIX = "Retry: "
MAX_ATTEMPTS = 2        # fixes per failure before the hub stops and shows them all
LOG_LINES = 150         # the end of the failed run's log given to the agent
HUB_ERROR = 125         # runs.EXIT_HUB_ERROR: the hub failed, not the project


def base_title(title: str) -> str:
    """The tool run's own title, without any Fix: / Retry: prefixes."""
    while title.startswith((FIX_PREFIX, RETRY_PREFIX)):
        title = title.removeprefix(FIX_PREFIX).removeprefix(RETRY_PREFIX)
    return title


def attempts(chain: list[dict]) -> int:
    """How many fixes this failure has had. `chain` is the failed run, then
    the run it follows, and so on back (each a dict with `title`); counting
    stops at the first run that is neither a Fix nor a Retry."""
    count = 0
    for run in chain:
        title = run["title"]
        if title.startswith(FIX_PREFIX):
            count += 1
        elif not title.startswith(RETRY_PREFIX):
            break
    return count


def signs(tool: str, params: str) -> bool:
    """A run that loads signing passwords (a signed Android bundle): after a
    fix, Dan checks the change before it runs again, never the hub on its own."""
    if tool != "android_build":
        return False
    try:
        return parse_params(params).get("kind", "debug") == "aab"     # the builder's own parser
    except ParamError:
        return True         # can't tell: treat it as signing


def why_not(run, is_tool: bool, chain: list[dict], max_attempts: int = MAX_ATTEMPTS) -> str | None:
    """Why this run can't be fixed and retried, or None if it can."""
    if not is_tool:
        return "Only a hub tool run can be fixed and retried."
    if run["finished_at"] is None:
        return "This run is still going."
    if run["exit_code"] == 0:
        return "This run worked: there is nothing to fix."
    if run["exit_code"] == HUB_ERROR:
        return "The hub itself failed here, not the project: an agent can't fix that from the project."
    if attempts(chain) >= max_attempts:
        return f"This failure has had {max_attempts} fixes already. Look at the attempts, then fix it by hand."
    return None


def log_tail(stdout: str | None, stderr: str | None, lines: int = LOG_LINES) -> str:
    """The end of the run's output and its errors, at most `lines` lines each."""
    parts = []
    for name, text in (("Output", stdout), ("Errors", stderr)):
        kept = (text or "").strip().splitlines()[-lines:]
        if kept:
            parts.append(f"{name} (last {len(kept)} lines):\n```\n" + "\n".join(kept) + "\n```")
    return "\n\n".join(parts) or "(The run printed nothing.)"


def fix_title(run_title: str) -> str:
    return FIX_PREFIX + base_title(run_title)


def retry_title(run_title: str) -> str:
    return RETRY_PREFIX + base_title(run_title)


def fix_description(tool: str, params: str, exit_code, stdout: str | None, stderr: str | None) -> str:
    """The fix task's request to the agent."""
    shown = params.strip() or "(none)"
    then = (f"this build signs, so Dan checks your change and then runs `{tool}` again."
            if signs(tool, params) else
            f"when you finish, the hub runs `{tool}` again with the same parameters.")
    return (
        f"The hub's `{tool}` tool failed on this project (exit code {exit_code}).\n\n"
        f"Parameters it ran with:\n```\n{shown}\n```\n\n"
        "Find the cause in the log below and fix it in the project with the smallest "
        f"change that works. Don't run the build or the tool yourself: {then}\n\n"
        "If the cause is outside the project (a missing SDK or program, a setting on "
        "this computer, or a bug in the hub's own tool), change nothing and say what "
        "is wrong and what Dan should do.\n\n"
        + log_tail(stdout, stderr)
    )


def should_retry(fix_run) -> bool:
    """Run the tool again only if the fix worked and changed something."""
    return fix_run is not None and fix_run["exit_code"] == 0 and bool(fix_run["files_changed"]) \
        and fix_run["files_changed"] != "[]"
