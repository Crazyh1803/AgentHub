"""Fix and retry (M1, Dan 2026-12-11, .ai/plans/self-maintenance.md).

A hub tool run that failed (a build, a model) goes to an agent as a
follow-up: the tool, its parameters and the end of its log. The agent fixes
the project; then the hub runs the same tool again with the same parameters,
as a follow-up of the fix. One thread: failed run -> Fix -> Retry -> Fix ...
Still five concepts: each step is an ordinary task and run.

M2 (Dan 2026-12-13): by default a failed tool run starts this by itself,
and a failed tool step in a plan tries it before the plan needs attention.
`fix_and_retry: {auto, max_attempts}` in config/settings.yaml; the button
stays either way.

Only the rules live here; app/main.py starts the runs. Deleting this file
and its route and button removes the feature.
"""

from dataclasses import dataclass
from pathlib import Path

import yaml

from app import limits
from app.heavy_lock import EXIT_LOCK_TIMEOUT, LOCK_BUSY
from app.log import log
from app.settings import SETTINGS_FILE, read_config
from app.stopping import EXIT_STOPPED
from app.tool_rewrite import NOT_DRAWN
from app.tools.base import ParamError, parse_params

FIX_PREFIX = "Fix: "
RETRY_PREFIX = "Retry: "
MAX_ATTEMPTS = 2        # fixes per failure before the hub stops and shows them all
MOST_ATTEMPTS = 5       # the highest cap: main._chain() reads 12 runs, enough to count 6 fixes
LOG_LINES = 150         # the end of the failed run's log given to the agent
HUB_ERROR = 125         # runs.EXIT_HUB_ERROR: the hub failed, not the project


@dataclass(frozen=True)
class Config:
    auto: bool = True               # a failed tool run fixes itself, without a click
    max_attempts: int = MAX_ATTEMPTS
    problem: str = ""        # why the settings could not be read; then auto is off


def load_config(path: Path = SETTINGS_FILE) -> Config:
    """`fix_and_retry:` in config/settings.yaml, read at each use; anything
    missing or bad keeps the default. A settings file that can't be read
    turns `auto` off: it may say so itself, and a fix spends tokens."""
    try:
        raw = read_config(path).get("fix_and_retry") or {}
    except FileNotFoundError:
        raw = {}
    except (OSError, yaml.YAMLError) as exc:
        log.warning(f"automatic fix and retry is off: {exc}")
        return Config(auto=False, problem=" ".join(str(exc).split()))
    if not isinstance(raw, dict):
        raw = {}
    auto = raw.get("auto", True)
    tries = raw.get("max_attempts", MAX_ATTEMPTS)
    if not isinstance(tries, int) or isinstance(tries, bool) or tries < 0:
        tries = MAX_ATTEMPTS
    return Config(auto if isinstance(auto, bool) else True, min(tries, MOST_ATTEMPTS))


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
    if run["exit_code"] == EXIT_STOPPED:
        return "You stopped this run: there is nothing to fix. Start it again when you want it."
    if run["exit_code"] == HUB_ERROR:
        return "The hub itself failed here, not the project: an agent can't fix that from the project."
    if (run["stderr"] or "").startswith(NOT_DRAWN):
        return "Nothing was drawn, because your words couldn't be turned into settings. Press Retry on the plan's page, or say it another way."
    if run["exit_code"] == EXIT_LOCK_TIMEOUT and LOCK_BUSY in (run["stderr"] or ""):
        return "It never started: another local job kept the graphics card busy. There is nothing to fix; run it again."
    if attempts(chain) >= max_attempts:
        return f"This failure has had {max_attempts} fixes already. Look at the attempts, then fix it by hand."
    return None


def auto_why_not(run, is_tool: bool, chain: list[dict], config: Config) -> str | None:
    """Why this run won't be fixed without a click, or None if it will (M2)."""
    if config.problem:
        return f"Automatic fix and retry is off until the settings can be read: {config.problem}"
    if not config.auto:
        return "Automatic fix and retry is off (fix_and_retry in the hub's settings)."
    if run["finished_at"] is not None and limits.hit_limit(run["exit_code"], run["stdout"], run["stderr"]):
        return "This run hit a usage limit: fixing the project won't help."
    return why_not(run, is_tool, chain, config.max_attempts)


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
