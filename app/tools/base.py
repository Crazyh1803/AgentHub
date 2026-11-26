"""The Tool interface: a program the hub runs itself, with no agent (v0.3).

A tool has the same shape as an agent adapter (`available()` and
`run(text, workdir)` returning a RunResult), so a tool run is recorded like
any other Run. The difference is the input: a tool gets no packed brief, only
the task's description read as `name=value` parameters, and it spends no
agent tokens. A tool is one subclass in its own file that sets `name` and
`executable` and builds its command line in `command_args()`.
"""

from datetime import datetime, timezone
from pathlib import Path

from app.adapters.base import RunResult, check_command, make_result, run_command

EXIT_BAD_INPUT = 126    # the hub could not read the parameters; nothing was run


class ParamError(ValueError):
    """A line of the task's parameters is not `name=value`."""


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


class Tool:
    name: str
    executable: str                 # looked up on PATH with shutil.which
    check_args: list[str] = ["--version"]
    check_timeout_s: float = 30
    run_timeout_s: float = 600      # the hub sets it from capabilities.yaml

    def command_args(self, params: dict[str, str], workdir: Path) -> list[str]:
        """Everything after the executable, built from the parameters."""
        raise NotImplementedError

    def command_line(self, text: str, workdir: Path) -> str:
        """The command as text, for the preview and the run log. Raises
        ParamError for bad parameters."""
        return _joined(self.executable, self.command_args(parse_params(text), workdir))

    def available(self) -> bool:
        """True if the program is on PATH and its check (--version) passes."""
        return check_command(self.executable, self.check_args, self.check_timeout_s)

    def run(self, text: str, workdir: Path) -> RunResult:
        """Read the parameters from text, run the program, wait."""
        try:
            params = parse_params(text)
            args = self.command_args(params, workdir)
        except ParamError as exc:
            result = make_result(self.name, datetime.now(timezone.utc), EXIT_BAD_INPUT, "", str(exc))
            result.command = f"{self.executable} (not run: bad parameters)"
            return result
        result = run_command(self.name, self.executable, args, workdir, self.run_timeout_s)
        result.command = _joined(self.executable, args)
        return result


def _joined(executable: str, args: list[str]) -> str:
    """The command line as text; arguments with spaces are quoted."""
    quoted = (f'"{arg}"' if not arg or any(c.isspace() for c in arg) else arg for arg in args)
    return " ".join([executable, *quoted])
