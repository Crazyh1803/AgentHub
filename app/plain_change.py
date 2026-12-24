"""Plain words at a picture check (PS1, .ai/plans/answerable-checks.md).

ComfyUI reads name=value lines, not notes. When Dan says what to change, the
step's next run first asks Qwen (local, free) to rewrite the settings, then
draws with them, all in one run: the page never waits, Stop works, and the
run's report says what Qwen changed. He sees the picture at the next check.
"""

from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from app import heavy_lock, stopping, tool_rewrite
from app.adapters.base import RunResult, make_result
from app.tools.base import EXIT_BAD_INPUT, ParamError

MAY_CHANGE = ("prompt", "seed", "count", "strength")     # never where it starts from or saves to


class WithWords:
    """Wraps a tool (like plans.AfterRun). `kept` is the step's input as the
    plan has it, `check` says why the changed input can't run ("" if it can),
    `save` keeps it once the picture is made."""

    def __init__(self, tool, qwen, tool_help: str, words: str, kept: str,
                 check: Callable[[str], str], save: Callable[[str], None]):
        self._inner, self._qwen, self._help, self._words, self._kept = tool, qwen, tool_help, words, kept
        self._check, self._save = check, save

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def run(self, text: str, workdir: Path) -> RunResult:
        started = datetime.now(timezone.utc)
        config = heavy_lock.load_config()       # the run holds the GPU lock for both; they can't share the memory
        heavy_lock.free_others(self._qwen.heavy_job, config)
        answer = self._qwen.run(tool_rewrite.rewrite_brief(self._inner.name, self._help, tool_rewrite.previous_params(text),
                                                               self._words), workdir)
        if stopping.asked():
            return self._failed(started, stopping.EXIT_STOPPED, "Stopped before the picture was drawn.")
        if answer.exit_code != 0:
            return self._failed(started, answer.exit_code, f"Qwen couldn't read your change: {answer.stderr.strip()[:300]}")
        try:
            changed = tool_rewrite.changes(answer.stdout, text, MAY_CHANGE)
            kept = tool_rewrite.apply(self._kept, changed)
        except ParamError as exc:
            return self._failed(started, EXIT_BAD_INPUT, f"{exc}. Say it another way, or edit its settings.")
        why = self._check(kept)
        if why:
            return self._failed(started, EXIT_BAD_INPUT, why)
        heavy_lock.free_others(self._inner.heavy_job, config)
        result = self._inner.run(tool_rewrite.apply(text, changed), workdir)
        said = "\n".join(f"{name}={value}" for name, value in changed.items())
        result.stdout = f"{result.stdout.rstrip()}\n\nYour change: {self._words}\nQwen's new settings:\n{said}\n"
        if result.exit_code == 0:
            self._save(kept)
        return result

    def _failed(self, started: datetime, code: int, why: str) -> RunResult:
        result = make_result(self._inner.name, started, code, "", why)
        result.command = "ComfyUI (not queued)"
        return result
