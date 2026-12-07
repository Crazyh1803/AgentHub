"""Local model adapter: `ollama run <model>`, brief on stdin (v0.2).

Free and offline, for small low-stakes text: docs drafts, comments,
summaries, flavor text. `ollama run` only answers; it cannot edit files or
run commands, so its brief asks for the content itself and the run's report
is that content. The hub never starts Ollama: when its server isn't running,
the health check fails and the router passes it over.
"""

import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from app.adapters.base import Adapter, RunResult
from app.procs import NO_WINDOW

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
    health_checks_model = True
    output_rules = TEXT_ONLY_RULES

    def command_args(self) -> list[str]:
        # The model is a positional argument, not a flag, and is required.
        # --think=false: a thinking model (qwen3.5) can spend its whole answer
        # budget thinking and reply with nothing. Models that don't think ignore it.
        return [*self.run_args, self.model or "", "--nowordwrap", "--hidethinking", "--think=false"]

    def available(self) -> bool:
        """A model is set, the server answers `ollama list` and lists it: with
        no model or a missing one every run would fail (Dan 2026-12-07)."""
        exe = shutil.which(self.executable)
        if exe is None or not self.model:
            return False
        try:
            done = subprocess.run([exe, *self.check_args], capture_output=True, text=True,
                                  encoding="utf-8", errors="replace",
                                  timeout=self.check_timeout_s, creationflags=NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            return False
        if done.returncode != 0:
            return False
        return has_model(done.stdout, self.model)

    def run(self, brief: str, workdir: Path) -> RunResult:
        if not self.model:
            return self._result(datetime.now(timezone.utc), EXIT_NO_MODEL, "",
                                "No model set for ollama: set `model` in config/capabilities.yaml.")
        result = super().run(brief, workdir)
        result.stderr = clean(result.stderr)
        return result


def has_model(listing: str, model: str) -> bool:
    """True if `ollama list` output names the model; a name without a tag
    means `:latest`, as Ollama reads it. The tag follows the last `/`, so a
    registry port (`host:5000/team/model`) is not a tag."""
    wanted = model if ":" in model.rsplit("/", 1)[-1] else f"{model}:latest"
    names = {line.split()[0] for line in listing.splitlines()[1:] if line.strip()}
    return wanted in names


def clean(text: str) -> str:
    """stderr without the spinner and control codes; blank lines dropped."""
    lines = (_NOISE.sub("", line).strip() for line in text.replace("\r", "\n").splitlines())
    return "\n".join(line for line in lines if line)
