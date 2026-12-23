"""The Adapter interface (see docs/features/adapter-interface.md).

A provider is one subclass in its own file that sets `name`, `executable` and
`run_args`. The brief always goes to the CLI on stdin, never as an argument.
"""

import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from app import stopping
from app.procs import NO_WINDOW, TREE_FLAGS, ProcessTree, tree_options

EXIT_TIMED_OUT = 124
EXIT_NOT_FOUND = 127
LOOK_EVERY_S = 0.25  # how often a waiting run looks whether it was asked to stop
STOP_GRACE_S = 5     # after a timeout or a stop: how long to wait for the stopped tree's last output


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
    tokens_cached: int | None = None   # the part of tokens_in the provider had cached (cheaper)
    command: str = ""              # tool runs: the command line the hub ran


class Adapter:
    name: str
    executable: str                 # looked up on PATH with shutil.which
    run_args: list[str]             # flags for a headless run that reads stdin
    output_args: list[str] = []     # makes the CLI answer in JSON; kept apart, as the hub swaps run_args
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
    # Environment variables for a run, on top of the hub's own (None: just those).
    env: dict[str, str] | None = None

    def command_args(self) -> list[str]:
        """Everything after the executable for a run."""
        model = [self.model_flag, self.model] if self.model else []
        return [*self.run_args, *self.output_args, *model, *self.stdin_args]

    def available(self) -> bool:
        """Run the CLI's check (its login status); False if missing, failing
        or logged out."""
        return check_command(self.executable, self.check_args, self.check_timeout_s)

    def logged_out(self) -> str:
        """For an agent that is down: how to log in, if being logged out is why.
        "": something else is wrong, or this CLI doesn't say."""
        return ""

    def run(self, brief: str, workdir: Path) -> RunResult:
        """Send the brief headless on stdin, wait, return output + exit code."""
        return run_command(
            self.name, self.executable, self.command_args(), workdir, self.run_timeout_s, stdin=brief,
            env=self.env,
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
    executable, a timeout or a stop (RV7): exit code 127, 124 or 130 with the
    reason in stderr.
    When supplied, env overrides the inherited environment for this child.
    Shared by agent adapters and hub tools (app/tools/)."""
    started = datetime.now(timezone.utc)
    if stopping.asked():        # a tool with several programs starts no more of them
        return make_result(name, started, stopping.EXIT_STOPPED, "", f"Stopped before {executable} started.")
    exe = shutil.which(executable)
    if exe is None:
        return make_result(name, started, EXIT_NOT_FOUND, "", f"{executable} was not found on PATH")
    options = {} if env is None else {"env": {**os.environ, **env}}
    try:
        proc = subprocess.Popen(
            [exe, *args],
            stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            cwd=workdir,
            shell=False,
            creationflags=NO_WINDOW | TREE_FLAGS,
            **tree_options(),
            **options,
        )
        tree = ProcessTree(proc)
    except OSError as exc:
        return make_result(name, started, EXIT_NOT_FOUND, "", f"Could not start {executable}: {exc}")
    try:
        cut_off, out, err = _collect(proc, tree, stdin, timeout_s)
    finally:
        tree.close()
    if cut_off:
        # Keep whatever the CLI wrote before it was stopped: often the only
        # record of what it was doing.
        why = "Stopped" if cut_off == stopping.EXIT_STOPPED else f"Timed out after {timeout_s / 60:g} minutes"
        note = f"{why}: the hub stopped {executable}. Anything above is what it wrote before that."
        stderr = "\n".join(part for part in (err.rstrip(), note) if part)
        return make_result(name, started, cut_off, out, stderr)
    return make_result(name, started, proc.returncode, out, err)


def _collect(proc: subprocess.Popen, tree: ProcessTree, stdin: str | None,
             timeout_s: float) -> tuple[int, str, str]:
    """Feed stdin and read both pipes until the child and every process
    holding its pipes are done, the time is up or the run is asked to stop.
    In the last two cases the whole tree is stopped and the reading gets a short, bounded wait: a process
    that escaped the tree can't keep the run busy.
    -> (0, or the exit code of what cut it off; out, err)"""
    deadline = time.monotonic() + timeout_s
    chunks: tuple[list[bytes], list[bytes]] = ([], [])
    given_up = threading.Event()
    readers = [_thread(_drain, proc.stdout, chunks[0], given_up),
               _thread(_drain, proc.stderr, chunks[1], given_up)]
    if stdin is not None:   # as text mode wrote it: local newlines, UTF-8
        _thread(_feed, proc.stdin, stdin.replace("\n", os.linesep).encode("utf-8", "replace"))
    cut_off = _wait_for(lambda seconds: _exited(proc, seconds), deadline)
    for reader in readers:       # a grandchild may still hold a pipe open
        cut_off = cut_off or _wait_for(lambda seconds: _joined(reader, seconds), deadline)
    if cut_off:
        tree.kill()
        for reader in readers:
            reader.join(STOP_GRACE_S)
        try:
            proc.wait(timeout=STOP_GRACE_S)
        except subprocess.TimeoutExpired:
            pass
        # A process outside the tree may still hold a pipe: its reader stops
        # at the next chunk or at the end, and keeps nothing more.
        given_up.set()
    return cut_off, _decoded(list(chunks[0])), _decoded(list(chunks[1]))


def _wait_for(done, deadline: float) -> int:
    """Wait until `done(seconds)`, which waits at most that long, is True: 0.
    Or the exit code of what came first: the deadline, or a stop."""
    while not done(max(0.0, min(LOOK_EVERY_S, deadline - time.monotonic()))):
        if stopping.asked():
            return stopping.EXIT_STOPPED
        if time.monotonic() >= deadline:
            return EXIT_TIMED_OUT
    return 0


def _exited(proc: subprocess.Popen, seconds: float) -> bool:
    try:
        proc.wait(timeout=seconds)
    except subprocess.TimeoutExpired:
        return False
    return True


def _joined(thread: threading.Thread, seconds: float) -> bool:
    thread.join(seconds)
    return not thread.is_alive()


def _thread(target, *args) -> threading.Thread:
    thread = threading.Thread(target=target, args=args, daemon=True)
    thread.start()
    return thread


def _drain(pipe, sink: list[bytes], given_up: threading.Event) -> None:
    try:
        while (chunk := pipe.read1(65536)) and not given_up.is_set():
            sink.append(chunk)
        pipe.close()
    except (OSError, ValueError):
        pass


def _feed(pipe, data: bytes) -> None:
    try:
        pipe.write(data)
        pipe.close()
    except (OSError, ValueError):   # the child stopped reading: not our error
        pass


def _decoded(chunks: list[bytes]) -> str:
    """Pipe bytes as text, with newlines as text mode would give them."""
    text = b"".join(chunks).decode("utf-8", "replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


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

