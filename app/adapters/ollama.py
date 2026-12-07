"""Local model adapter: `ollama run <model>`, brief on stdin (v0.2).

Free and offline, for small low-stakes text: docs drafts, comments,
summaries, flavor text. `ollama run` only answers; it cannot edit files or
run commands, so its brief asks for the content itself and the run's report
is that content. The hub never starts Ollama: when its server isn't running,
the health check fails and the router passes it over.
"""

import re
from datetime import datetime, timezone
from pathlib import Path

from app.adapters.base import Adapter, RunResult

# Spinner frames and terminal control codes `ollama run` writes to stderr.
_NOISE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|[\u2800-\u28ff]")
EXIT_NO_MODEL = 2

TEXT_ONLY_RULES = """\
- You cannot edit files or run commands. Reply with the content itself.
- For a file, give its path on one line, then its full new text in a fenced block.
- Keep to what this task asks. No preamble, no closing remarks."""


class Ollama(Adapter):
    name = "ollama"
    executable = "ollama"
    heavy_job = "qwen"              # one heavy local job at a time (app/heavy_lock.py)
    run_args = ["run"]
    # Fails when the Ollama server isn't running.
    check_args = ["list"]
    output_rules = TEXT_ONLY_RULES

    def command_args(self) -> list[str]:
        # The model is a positional argument, not a flag, and is required.
        # --think=false: a thinking model (qwen3.5) can spend its whole answer
        # budget thinking and reply with nothing. Models that don't think ignore it.
        return [*self.run_args, self.model or "", "--nowordwrap", "--hidethinking", "--think=false"]

    def run(self, brief: str, workdir: Path) -> RunResult:
        if not self.model:
            return self._result(datetime.now(timezone.utc), EXIT_NO_MODEL, "",
                                "No model set for ollama: set `model` in config/capabilities.yaml.")
        result = super().run(brief, workdir)
        result.stderr = clean(result.stderr)
        return result


def clean(text: str) -> str:
    """stderr without the spinner and control codes; blank lines dropped."""
    lines = (_NOISE.sub("", line).strip() for line in text.replace("\r", "\n").splitlines())
    return "\n".join(line for line in lines if line)
