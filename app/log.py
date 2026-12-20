"""The hub's own log (RV14, 2026-12-20): `log.warning("...")` in any module.

Messages go to the console, as "Agent Hub: ...", and once the hub has its
database to `<data folder>/logs/agent-hub.log` (hub.db's; each database has
its own), with the time, the level, the place in the code and the run they
are about ([run 12]); five older files of 1 MB are kept. What
the web server says of a page that failed goes there too. Name a run by its
number in a message. The file stays on this computer: an error's own words
may quote anything, so what Diagnostics copies from it leaves them out.
"""

import contextvars
import logging
import logging.handlers
import sys
import traceback
from contextlib import contextmanager
from pathlib import Path

MAX_BYTES = 1_000_000
KEEP = 5
LONGEST = 20_000        # characters of one message, or of its further lines
PLACE, KIND, QUOTED = "  @ ", "  = ", "    | "
APP = Path(__file__).resolve().parent
# Whose messages go to the file: the hub's, its modules' own loggers, and the
# web server's, with the traceback of a page that failed.
LOGGERS = ("agenthub", "app", "uvicorn.error")

log = logging.getLogger("agenthub")
_run: contextvars.ContextVar[int | None] = contextvars.ContextVar("run", default=None)
_file: logging.Handler | None = None


class _Console(logging.StreamHandler):
    """sys.stderr as it is now: the desktop app sets it after the imports, and it may be None."""

    def emit(self, record: logging.LogRecord) -> None:
        if sys.stderr is not None:
            self.stream = sys.stderr
            super().emit(record)


class _RunFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        run = _run.get()
        record.run = f"[run {run}] " if run is not None else ""
        return True


class _Format(logging.Formatter):
    """One entry line; under it, marked so nobody's text can pass for them, the
    error's places in the hub's code (PLACE) and its kind (KIND). Every other
    further line, a message's or an error's own, starts with QUOTED."""

    def format(self, record: logging.LogRecord) -> str:
        first, *more = record.getMessage().splitlines() or [""]
        record.message, record.asctime = first[:LONGEST], self.formatTime(record, self.datefmt)
        lines = [self.formatMessage(record)]
        if record.exc_info and record.exc_info[1] is not None:
            error = record.exc_info[1]
            for frame in traceback.extract_tb(error.__traceback__):
                path = Path(frame.filename)
                if path.is_relative_to(APP):
                    lines.append(f"{PLACE}app/{path.relative_to(APP).as_posix()}:{frame.lineno} in {frame.name}")
            lines.append(f"{KIND}{type(error).__name__}")
            more += "".join(traceback.format_exception(error)).splitlines()
        quoted = "\n".join(QUOTED + line for line in more)
        if len(quoted) > LONGEST:       # the end says what went wrong
            quoted = f"{QUOTED}(cut)\n{QUOTED}{quoted[-LONGEST:].split(chr(10), 1)[-1].removeprefix(QUOTED)}"
        return "\n".join(lines + [quoted] if quoted else lines)


def _prepare() -> None:
    if log.handlers:
        return
    console = _Console()
    console.setFormatter(logging.Formatter("Agent Hub: %(message)s"))
    console.setLevel(logging.WARNING)
    log.addHandler(console)
    log.setLevel(logging.INFO)
    log.propagate = False


_prepare()


@contextmanager
def about_run(run_id: int):
    """Everything logged inside, in this thread, names this run."""
    token = _run.set(run_id)
    try:
        yield
    finally:
        _run.reset(token)


def path_for(db_path: Path) -> Path:
    return db_path.parent / "logs" / f"agent-{db_path.stem}.log"


def start(db_path: Path) -> None:
    """Also write to the file. Only for the hub that holds the database: two
    programs writing one file would stop it from rotating."""
    global _file
    stop()
    try:
        path_for(db_path).parent.mkdir(parents=True, exist_ok=True)
        _file = logging.handlers.RotatingFileHandler(
            path_for(db_path), maxBytes=MAX_BYTES, backupCount=KEEP, encoding="utf-8", errors="replace")
    except OSError as exc:
        log.warning(f"no log file: {exc}")
        return
    _file.setFormatter(_Format("%(asctime)s %(levelname)s %(module)s:%(lineno)d %(run)s%(message)s", "%Y-%m-%d %H:%M:%S"))
    _file.addFilter(_RunFilter())
    for name in LOGGERS:
        logging.getLogger(name).addHandler(_file)


def stop() -> None:
    global _file
    if _file is not None:
        for name in LOGGERS:
            logging.getLogger(name).removeHandler(_file)
        _file.close()
        _file = None


def tail(db_path: Path, lines: int) -> list[str]:
    """The newest lines of the log, oldest first, also from the file before
    when this one was just begun."""
    found: list[str] = []
    newest, handler = path_for(db_path), _file
    if handler is not None:
        handler.acquire()           # no new file between the two reads
    try:
        for path in (newest, newest.with_name(f"{newest.name}.1")):
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                break
            found = text.splitlines()[-(lines - len(found)):] + found
            if len(found) >= lines:
                break
    finally:
        if handler is not None:
            handler.release()
    return found
