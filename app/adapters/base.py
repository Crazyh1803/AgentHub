"""The Adapter interface (see ARCHITECTURE.md).

A provider is one subclass in its own file that sets `name`, `executable` and
`run_args`. The brief always goes to the CLI on stdin, never as an argument.
"""

import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

EXIT_TIMED_OUT = 124
EXIT_NOT_FOUND = 127


@dataclass(kw_only=True)
class RunResult:
    """What one run produced. The adapter fills in what it knows; the hub
    adds the rest (ids, brief path, diff) when it records the run."""

    run_id: int | None = None
    agent: str
    task_id: int | None = None
    started_at: datetime
    finished_at: datetime
    duration_s: float
    exit_code: int
    stdout: str
    stderr: str
    brief_path: Path | None = None
    diff: str = ""
    files_changed: list[str] = field(default_factory=list)
    tokens_in: int | None = None
    tokens_out: int | None = None


class Adapter:
    name: str
    executable: str                 # looked up on PATH with shutil.which
    run_args: list[str]             # flags for a headless run that reads stdin
    stdin_args: list[str] = []      # last on the line, e.g. "-" for "read the prompt from stdin"
    model_flag: str = "--model"
    # The health check. A provider sets its CLI's "am I logged in?" command,
    # which fails when signed out; --version would pass even then.
    check_args: list[str] = ["--version"]
    check_timeout_s: float = 30
    # The hub sets these per agent from capabilities.yaml.
    run_timeout_s: float = 1800
    model: str | None = None        # None: the CLI's own default model
    # The brief's "Output rules"; None: the packer's (edit files, report).
    output_rules: str | None = None

    def command_args(self) -> list[str]:
        """Everything after the executable for a run."""
        model = [self.model_flag, self.model] if self.model else []
        return [*self.run_args, *model, *self.stdin_args]

    def available(self) -> bool:
        """Run the CLI's check (its login status); False if missing, failing
        or logged out."""
        exe = shutil.which(self.executable)
        if exe is None:
            return False
        try:
            result = subprocess.run(
                [exe, *self.check_args],
                capture_output=True,
                timeout=self.check_timeout_s,
                shell=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return result.returncode == 0

    def run(self, brief: str, workdir: Path) -> RunResult:
        """Send the brief headless on stdin, wait, return output + exit code."""
        started = datetime.now(timezone.utc)
        exe = shutil.which(self.executable)
        if exe is None:
            return self._result(started, EXIT_NOT_FOUND, "", f"{self.executable} was not found on PATH")
        try:
            done = subprocess.run(
                [exe, *self.command_args()],
                input=brief,
                cwd=workdir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.run_timeout_s,
                shell=False,
            )
        except subprocess.TimeoutExpired as exc:
            # Keep whatever the CLI wrote before it was stopped: often the only
            # record of what it was doing.
            note = (
                f"Timed out after {self.run_timeout_s / 60:g} minutes: the hub stopped "
                f"{self.executable}. Anything above is what it wrote before that."
            )
            stderr = "\n".join(part for part in (_text(exc.stderr).rstrip(), note) if part)
            return self._result(started, EXIT_TIMED_OUT, _text(exc.stdout), stderr)
        except OSError as exc:
            return self._result(started, EXIT_NOT_FOUND, "", f"Could not start {self.executable}: {exc}")
        return self._result(started, done.returncode, done.stdout, done.stderr)

    def _result(self, started: datetime, exit_code: int, stdout: str, stderr: str) -> RunResult:
        finished = datetime.now(timezone.utc)
        return RunResult(
            agent=self.name,
            started_at=started,
            finished_at=finished,
            duration_s=round((finished - started).total_seconds(), 3),
            exit_code=exit_code,
            stdout=stdout,
            stderr=stderr,
        )


def _text(output: str | bytes | None) -> str:
    """Captured output as text; after a timeout it can be bytes, text or None."""
    if output is None:
        return ""
    if isinstance(output, bytes):
        return output.decode("utf-8", "replace")
    return output
