"""Plain words about a ComfyUI picture (PS1, PM3; .ai/plans/picture-makers.md).

ComfyUI reads name=value lines, not notes. When Dan says what to change, or
only that he doesn't like it, the next run first has the settings rewritten,
then draws with them, all in one run: the page never waits, Stop works, and
the run's report says what changed. An agent that sees the picture does it
(app/picture_help.py), the next one if it can't; Qwen (local, free, sees
nothing) is last. He sees the picture at the next check, or on the run's page.
"""

from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path

from app import heavy_lock, limits, picture_help, stopping, tool_rewrite
from app.adapters.base import RunResult, make_result
from app.tools.base import EXIT_BAD_INPUT, ParamError, parse_params

MAY_CHANGE = ("prompt", "seed", "count", "strength")     # Qwen: never where it starts from or saves to


class WithWords:
    """Wraps a tool (like plans.AfterRun). `kept` is the input to change as it
    is saved, `check` says why the changed input can't run ("" if it can),
    `use` records the settings the tool is about to run with, and `save`
    keeps the changed input once the picture is made. `helpers` are the
    agents that can look, by name; `qwen` is None when Ollama is down."""

    def __init__(self, tool, qwen, tool_help: str, words: str, kept: str, check: Callable[[str], str],
                 use: Callable[[str], None], save: Callable[[str], None], helpers: Mapping | None = None,
                 pictures: picture_help.Pictures | None = None):
        self._inner, self._qwen, self._help, self._words, self._kept = tool, qwen, tool_help, words, kept
        self._check, self._use, self._save = check, use, save
        self._helpers, self._pictures = helpers or {}, pictures or picture_help.Pictures()

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def run(self, text: str, workdir: Path) -> RunResult:
        started = datetime.now(timezone.utc)
        problems, by, answer, new = [], "", None, None
        for by, helper in self._helpers.items():
            answer = picture_help.ask(helper, self._words, tool_rewrite.previous_params(text), self._pictures)
            if stopping.asked():
                break
            if answer.exit_code != 0:
                if limits.hit_limit(answer.exit_code, answer.stdout, answer.stderr):
                    limits.rest(by)
                problems.append(f"{by} couldn't look at it")
                continue
            cannot = picture_help.said(answer.stdout).get("cannot")
            if cannot:          # about ComfyUI, not this helper: asking the next one too only costs more
                return self._failed(started, EXIT_BAD_INPUT, f"ComfyUI can't do this: {cannot} In a plan, Give to an "
                                    "agent has one that can draw try it.", answer)
            try:
                new = self._changed(text, answer.stdout, picture_help.MAY_CHANGE)
                self._inner.command_line(new[1], workdir)       # a workflow or setting it made up
                break
            except ParamError as exc:
                problems.append(f"{by}'s settings didn't work ({exc})")
                new = None
        if new is None and not stopping.asked() and self._qwen is not None and self._words != picture_help.BETTER:
            by = "Qwen"
            self._make_room(self._qwen)
            answer = self._qwen.run(tool_rewrite.rewrite_brief(
                self._inner.name, self._help, tool_rewrite.previous_params(text), self._words), workdir)
            if answer.exit_code != 0:
                problems.append(f"Qwen couldn't read your change: {answer.stderr.strip()[:300]}")
            else:
                try:
                    new = self._changed(text, answer.stdout, MAY_CHANGE)
                except ParamError as exc:
                    problems.append(str(exc))
        if stopping.asked():
            return self._failed(started, stopping.EXIT_STOPPED, "Stopped before the picture was drawn.", answer)
        if new is None:
            return self._failed(started, EXIT_BAD_INPUT, "; ".join(problems or ["Nothing that can look at it is available"])
                                + ". Say it another way, or edit its settings.", answer)
        kept, settings, changed = new
        self._use(f"{tool_rewrite.ASKED}{' '.join(self._words.split())}\n{settings}")
        self._make_room(self._inner)
        result = self._inner.run(settings, workdir)
        # Not in stdout: the hub looks there for the pictures it made.
        lines = [f"Your change: {' '.join(self._words.split())}", *picture_help.report(answer.stdout if by != "Qwen" else ""),
                 f"{by}'s settings: {'; '.join(f'{name}={value}' for name, value in changed.items())}"]
        result.command = "\n".join([result.command, *lines])
        self._count(result, answer)
        if result.exit_code == 0:
            self._save(kept)
        return result

    def _changed(self, text: str, answer: str, may_change: tuple[str, ...]) -> tuple[str, str, dict[str, str]]:
        """(the kept input, the input to run, what changed). Raises ParamError."""
        changed = tool_rewrite.changes(answer, text, may_change)
        before, was = parse_params(tool_rewrite.previous_params(text)).get("workflow"), changed.get("workflow")
        # A strength was for the old workflow: the new one may not take it.
        drop = () if was in (None, before) or "strength" in changed else ("strength",)
        kept, settings = (tool_rewrite.apply(old, changed, drop) for old in (self._kept, text))
        why = self._check(kept)
        if why:
            raise ParamError(why)
        return kept, settings, changed

    @staticmethod
    def _make_room(runner) -> None:
        """Qwen and ComfyUI can't share the memory. The run holds the GPU
        lock for both; with the lock switched off, nothing is unloaded."""
        config = heavy_lock.load_config()
        if config.enabled:
            heavy_lock.free_others(runner.heavy_job, config)

    @staticmethod
    def _count(result: RunResult, answer: RunResult | None) -> None:
        if answer is not None:
            result.tokens_in, result.tokens_out, result.tokens_cached = (
                answer.tokens_in, answer.tokens_out, answer.tokens_cached)

    def _failed(self, started: datetime, code: int, why: str, answer: RunResult | None) -> RunResult:
        result = make_result(self._inner.name, started, code, "", f"{tool_rewrite.NOT_DRAWN} {why}")
        result.command = "ComfyUI (not queued)"
        self._count(result, answer)
        return result
