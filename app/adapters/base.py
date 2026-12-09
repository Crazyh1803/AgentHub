"""The Adapter interface (see ARCHITECTURE.md).

A provider is one subclass in its own file that sets `name`, `executable` and
`run_args`. The brief always goes to the CLI on stdin, never as an argument.
"""

import os
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from app.procs import NO_WINDOW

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
    command: str = ""              # tool runs: the command line the hub ran


class Adapter:
    name: str
    executable: str                 # looked up on PATH with shutil.which
    run_args: list[str]             # flags for a headless run that reads stdin
    stdin_args: list[str] = []      # last on the line, e.g. "-" for "read the prompt from stdin"
    model_flag: str = "--model"
    # The health check. A provider sets its CLI's "am I logged in?" command,
    # which fails when signed out; --version would pass even then.
    check_args: list[str] = ["--version"]
    # True when available() checks `model` too (ollama: is it installed?),
    # so a model picked on a task is worth its own check.
    health_checks_model: bool = False
    check_timeout_s: float = 30
    # The hub sets these per agent from capabilities.yaml.
    run_timeout_s: float = 1800
    model: str | None = None        # None: the CLI's own default model
    # The brief's "Output rules"; None: the packer's (edit files, report).
    output_rules: str | None = None
    # One more rule this agent always gets, also in prompts the packer doesn't
    # build (the planner's). Codex: don't start a browser (Dan, 2026-12-06).
    extra_rule: str | None = None
    # Flags for a run that may only read its brief and reply: no edits, no
    # commands, no tools (R5's plan summary). None: this CLI has no such mode,
    # so it never gets that kind of run.
    read_only_args: list[str] | None = None

    def command_args(self) -> list[str]:
        """Everything after the executable for a run."""
        model = [self.model_flag, self.model] if self.model else []
        return [*self.run_args, *model, *self.stdin_args]

    def available(self) -> bool:
        """Run the CLI's check (its login status); False if missing, failing
        or logged out."""
        return check_command(self.executable, self.check_args, self.check_timeout_s)

    def run(self, brief: str, workdir: Path) -> RunResult:
        """Send the brief headless on stdin, wait, return output + exit code."""
        return run_command(
            self.name, self.executable, self.command_args(), workdir, self.run_timeout_s, stdin=brief
        )

    def _result(self, started: datetime, exit_code: int, stdout: str, stderr: str) -> RunResult:
        return make_result(self.name, started, exit_code, stdout, stderr)


def check_command(executable: str, args: list[str], timeout_s: float) -> bool:
    """True if the executable is on PATH and `executable *args` exits 0."""
    exe = shutil.which(executable)
    if exe is None:
        return False
    try:
        result = subprocess.run(
            [exe, *args], capture_output=True, timeout=timeout_s, shell=False, creationflags=NO_WINDOW
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def run_command(
    name: str, executable: str, args: list[str], workdir: Path, timeout_s: float,
    stdin: str | None = None, *, env: dict[str, str] | None = None,
) -> RunResult:
    """Run `executable *args` in workdir and wait. Never raises for a missing
    executable or a timeout: exit code 127 or 124 with the reason in stderr.
    When supplied, env overrides the inherited environment for this child.
    Shared by agent adapters and hub tools (app/tools/)."""
    started = datetime.now(timezone.utc)
    exe = shutil.which(executable)
    if exe is None:
        return make_result(name, started, EXIT_NOT_FOUND, "", f"{executable} was not found on PATH")
    options = {} if env is None else {"env": {**os.environ, **env}}
    try:
        done = subprocess.run(
            [exe, *args],
            input=stdin,
            stdin=subprocess.DEVNULL if stdin is None else None,
            cwd=workdir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            shell=False,
            creationflags=NO_WINDOW,
            **options,
        )
    except subprocess.TimeoutExpired as exc:
        # Keep whatever the CLI wrote before it was stopped: often the only
        # record of what it was doing.
        note = (
            f"Timed out after {timeout_s / 60:g} minutes: the hub stopped "
            f"{executable}. Anything above is what it wrote before that."
        )
        stderr = "\n".join(part for part in (_text(exc.stderr).rstrip(), note) if part)
        return make_result(name, started, EXIT_TIMED_OUT, _text(exc.stdout), stderr)
    except OSError as exc:
        return make_result(name, started, EXIT_NOT_FOUND, "", f"Could not start {executable}: {exc}")
    return make_result(name, started, done.returncode, done.stdout, done.stderr)


def make_result(name: str, started: datetime, exit_code: int, stdout: str, stderr: str) -> RunResult:
    finished = datetime.now(timezone.utc)
    return RunResult(
        agent=name,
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
