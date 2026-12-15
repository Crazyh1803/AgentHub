"""The Tool interface: a program the hub runs itself, with no agent (v0.3).

A tool has the same shape as an agent adapter (`available()` and
`run(text, workdir)` returning a RunResult), so a tool run is recorded like
any other Run. The difference is the input: a tool gets no packed brief, only
the task's description read as `name=value` parameters, and it spends no
agent tokens. A tool is one subclass in its own file that sets `name` and
`executable` and builds its command line in `command_args()`, or several
command lines in `commands()`.
"""

import subprocess
from datetime import datetime, timezone
from pathlib import Path

from app.adapters.base import RunResult, check_command, make_result, run_command

EXIT_BAD_INPUT = 126    # the hub could not use the task's input; nothing was run


class ParamError(ValueError):
    """The task's input can't be used: a line is not `name=value`, or the
    files the tool needs are missing."""


def parse_params(text: str) -> dict[str, str]:
    """`name=value` per line; blank lines and lines starting with # are
    skipped. Raises ParamError naming the first bad line."""
    params = {}
    for number, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, value = line.partition("=")
        name = name.strip()
        if not sep or not name or not name.replace("_", "").isalnum():
            raise ParamError(f"Line {number} is not name=value: {line}")
        params[name] = value.strip()
    return params


def source_files(chosen: str, workdir: Path, folder: str, suffix: str, hint: str = "") -> list[Path]:
    """The files a tool works on: the one named by the `file` parameter
    (inside the project, with this suffix), or every *<suffix> in folder/.
    Raises ParamError when there are none."""
    if chosen:
        source = (workdir / chosen).resolve()
        if source.suffix.lower() != suffix or not source.is_relative_to(workdir.resolve()):
            raise ParamError(f"file={chosen} must be a {suffix} file inside the project")
        if not source.is_file():
            raise ParamError(f"file={chosen} does not exist")
        return [workdir / source.relative_to(workdir.resolve())]
    sources = sorted((workdir / folder).glob(f"*{suffix}"))
    if not sources:
        raise ParamError(f"There are no {suffix} files in {folder}/{hint}")
    return sources


def number_param(params: dict[str, str], name: str, default: float, low: float, high: float,
                 whole: bool = True) -> float:
    """params[name] (removed from params) as a number from low to high, or
    the default when it isn't given. Raises ParamError."""
    value = params.pop(name, "").strip()
    if not value:
        return default
    try:
        number = int(value) if whole else float(value)
    except ValueError:
        raise ParamError(f"{name}={value} is not a {'whole ' if whole else ''}number") from None
    if not low <= number <= high:
        raise ParamError(f"{name} must be {low:g} to {high:g}")
    return number


class Tool:
    name: str
    executable: str                 # a name on PATH, or a full path (capabilities.yaml)
    check_args: list[str] = ["--version"]
    check_timeout_s: float = 30
    run_timeout_s: float = 600      # per command; the hub sets it from capabilities.yaml
    optional: bool = False          # a pipeline skips it, instead of refusing to start, while it can't run
    looked_at: bool = False         # IP3: makes pictures or models Dan should see before later steps use them

    def makes_pictures(self, params: dict[str, str]) -> bool:
        """IP3: whether a step with these parameters makes something to look
        at; a tool with a report-only mode says no for it."""
        return self.looked_at

    def configure(self, entry: dict) -> None:
        """Take settings from the tool's capabilities.yaml entry. `executable`
        is a full path, for a program that isn't on PATH. A tool with
        settings of its own extends this."""
        path = entry.get("executable")
        if isinstance(path, str) and path.strip():
            self.executable = str(Path(path.strip()).expanduser())

    def command_args(self, params: dict[str, str], workdir: Path) -> list[str]:
        """Everything after the executable, built from the parameters. A tool
        that runs one command sets this; one that runs several sets commands()."""
        raise NotImplementedError

    def commands(self, params: dict[str, str], workdir: Path) -> list[list[str]]:
        """The argument lists to run, in order; the run stops at the first
        that fails. Raises ParamError when the input can't be used."""
        return [self.command_args(params, workdir)]

    def command_line(self, text: str, workdir: Path) -> str:
        """The commands as text, one per line, for the preview and the run
        log. Raises ParamError for bad input."""
        commands = self.commands(parse_params(text), workdir)
        return "\n".join(_joined(self.executable, args) for args in commands)

    def available(self) -> bool:
        """True if the program is found and its check (--version) passes."""
        return check_command(self.executable, self.check_args, self.check_timeout_s)

    def guide(self) -> str | None:
        """How an agent writes this tool's input files, for a brief whose task
        names the tool (app.tools.tool_guides). None: the tool has no guide."""
        return None

    def run(self, text: str, workdir: Path) -> RunResult:
        """Read the parameters from text, run each command, wait."""
        started = datetime.now(timezone.utc)
        try:
            commands = self.commands(parse_params(text), workdir)
        except ParamError as exc:
            result = make_result(self.name, started, EXIT_BAD_INPUT, "", str(exc))
            result.command = f"{self.executable} (not run: bad input)"
            return result
        return self.run_commands(commands, workdir, started)

    def run_commands(self, commands: list[list[str]], workdir: Path, started: datetime) -> RunResult:
        """Run the argument lists in order, stopping at the first that fails."""
        lines = [_joined(self.executable, args) for args in commands]
        several = len(commands) > 1
        out, err, exit_code = [], [], 0
        for line, args in zip(lines, commands):
            one = run_command(self.name, self.executable, args, workdir, self.run_timeout_s)
            # With several commands, each one's output is headed by its command line.
            head = f"$ {line}\n" if several else ""
            if one.stdout.strip() or several:
                out.append(f"{head}{one.stdout}".rstrip())
            if one.stderr.strip():
                err.append(f"{head}{one.stderr}".rstrip())
            exit_code = one.exit_code
            if exit_code != 0:
                break
        result = make_result(self.name, started, exit_code, "\n\n".join(out), "\n\n".join(err))
        result.command = "\n".join(lines)
        return result


def _joined(executable: str, args: list[str]) -> str:
    """The command line as text, quoted the way Windows passes it."""
    return subprocess.list2cmdline([executable, *args])
