"""How a finished task or plan reports back, and whether it may ask first
(R1, Dan 2026-12-09, `.ai/plans/conversational-reports.md`).

`config/reports.yaml` holds two values, read at each use:
- `style`: `detailed` (the run page as it was) or `summary` (a short note:
  done, needs you, next; the details folded underneath).
- `ask_first`: `off` or `when_unclear` (an agent may come back with at most
  three questions before it starts a task or writes a plan).

Settings > General changes them. With `summary`, a single task's brief asks
for a SUMMARY block (R2) and the run page shows it on top. With
`when_unclear`, it may answer with a QUESTIONS block instead (R3), answered
from the run page. Deleting this module means removing its calls in main.py.
"""

import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path

import yaml

from app.settings import ROOT

CONFIG_FILE = ROOT / "config" / "reports.yaml"
STYLES = ("detailed", "summary")
ASK_FIRST = ("off", "when_unclear")
_lock = threading.Lock()     # two saves at once never lose one's change


@dataclass(frozen=True)
class Reports:
    style: str = "detailed"
    ask_first: str = "off"


def load(path: Path | None = None) -> Reports:
    """The saved choice; the default for anything missing or unknown.
    `path`: CONFIG_FILE when None, looked up at each call."""
    try:
        return _parse((path or CONFIG_FILE).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return Reports()


def _parse(text: str) -> Reports:
    try:
        raw = yaml.safe_load(text) or {}
    except yaml.YAMLError:
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    style = raw.get("style") if raw.get("style") in STYLES else Reports.style
    ask = raw.get("ask_first")
    ask = "off" if ask is False else ask        # YAML reads a bare `off` as false
    ask = ask if ask in ASK_FIRST else Reports.ask_first
    return Reports(style=style, ask_first=ask)


def save(key: str, value: str, path: Path = CONFIG_FILE) -> None:
    """Set `style` or `ask_first`, keeping the file's other lines and comments.
    Raises ValueError for an unknown key or value. A reader never sees half a
    file (written beside it, then swapped in)."""
    allowed = {"style": STYLES, "ask_first": ASK_FIRST}.get(key)
    if allowed is None or value not in allowed:
        raise ValueError(f"Unknown setting {key}: {value}")
    with _lock:
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
        # The whole value, up to a comment or the line's end.
        line = re.compile(rf"(?m)^{key}:[ \t]*[^\n#]*?(?=[ \t]*(?:#|$))")
        text, count = line.subn(f"{key}: {value}", text, count=1)
        if count == 0:
            text = text.rstrip("\n") + ("\n" if text else "") + f"{key}: {value}\n"
        try:
            saved = yaml.safe_load(text)
        except yaml.YAMLError:
            saved = None
        stored = saved.get(key) if isinstance(saved, dict) else None
        if ("off" if stored is False else stored) != value:
            raise ValueError(f"{path.name} can't be read; fix it by hand, then try again.")
        temporary = path.with_name(path.name + ".tmp")
        temporary.write_text(text, encoding="utf-8", newline="")     # keep LF on Windows
        os.replace(temporary, path)


# --- the summary a run ends with (R2) -------------------------------------------

LABELS = {"done": "Done", "needs you": "Needs you", "next": "Next"}

SUMMARY_RULE = """\
- Then end your reply with this block, in plain words for the person who sent the
  task (no code, a line or two each; write "nothing" when there is none):
  SUMMARY
  Done: what you did and what it changed.
  Needs you: anything they must do, decide or check.
  Next: what you recommend doing next.
  END SUMMARY"""

_START = re.compile(r"^\W*summary\W*$", re.IGNORECASE)
_END = re.compile(r"^\W*end summary\W*$", re.IGNORECASE)
_LABEL = re.compile(r"^[\s\-*>#]*(done|needs you|next)\W*?:\**\s*(.*)$", re.IGNORECASE)


def with_summary(output_rules: str) -> str:
    """The brief's output rules with the summary block asked for."""
    return f"{output_rules.rstrip()}\n{SUMMARY_RULE}"


def parse_summary(text: str | None) -> dict[str, str] | None:
    """The last complete SUMMARY ... END SUMMARY block in a run's output:
    {"Done", "Needs you", "Next"} (a part the agent left out is ""), or None
    if there is none. A block cut off before END SUMMARY doesn't count.
    Tolerates markdown around the labels (bullets, bold, a heading)."""
    lines = (text or "").splitlines()
    starts = [i for i, line in enumerate(lines) if _START.match(line.strip())]
    for start in reversed(starts):
        parts: dict[str, list[str]] = {}
        current = None
        closed = False
        for line in lines[start + 1:]:
            stripped = line.strip()
            if _END.match(stripped):
                closed = True
                break
            if _START.match(stripped):      # another block began: this one was never closed
                break
            if stripped.startswith("```"):
                continue
            label = _LABEL.match(stripped)
            if label:
                current = LABELS[label.group(1).lower()]
                parts[current] = [label.group(2).strip().strip("*").strip()]
            elif current and stripped:
                parts[current].append(stripped)
        found = {name: " ".join(w for w in parts.get(name, []) if w) for name in LABELS.values()}
        if closed and any(found.values()):
            return found
    return None


# --- questions before a task starts (R3) -----------------------------------------

MAX_QUESTIONS = 3
ASK_MARK = "do not start: reply only with a QUESTIONS block"

ASK_RULE = f"""\
- Before you change anything: if something you need to decide is genuinely unclear
  (what is wanted, a choice only the sender can make), {ASK_MARK} of at most
  {MAX_QUESTIONS} short questions, and change no files. Otherwise do the work and don't ask.
  QUESTIONS
  1. ...
  END QUESTIONS"""

_Q_START = re.compile(r"^\W*questions\W*$", re.IGNORECASE)
_Q_END = re.compile(r"^\W*end questions\W*$", re.IGNORECASE)
_Q_ITEM = re.compile(r"^(?:\d+[.)]|[-*])\s+(.*)$")


PLAN_ASK_RULE = f"""\
## Before you plan
If something only the owner can decide is genuinely unclear (what is wanted, a choice
that changes the plan), {ASK_MARK} of at most {MAX_QUESTIONS} short questions instead of
the JSON. Otherwise write the plan and don't ask.
QUESTIONS
1. ...
END QUESTIONS"""


def with_ask(output_rules: str) -> str:
    """The brief's output rules with leave to ask first."""
    return f"{ASK_RULE}\n{output_rules.rstrip()}"


def parse_questions(text: str | None) -> list[str] | None:
    """The questions in the last complete QUESTIONS ... END QUESTIONS block of
    a run's output (at most MAX_QUESTIONS), or None if there is none."""
    lines = (text or "").splitlines()
    starts = [i for i, line in enumerate(lines) if _Q_START.match(line.strip())]
    for start in reversed(starts):
        questions: list[str] = []
        closed = False
        for line in lines[start + 1:]:
            stripped = line.replace("**", "").strip()
            if _Q_END.match(stripped):
                closed = True
                break
            if _Q_START.match(stripped):        # another block began: this one was never closed
                break
            if not stripped or stripped.startswith("```"):
                continue
            item = _Q_ITEM.match(stripped)
            if item:
                questions.append(item.group(1).strip())
            elif questions:
                questions[-1] = f"{questions[-1]} {stripped}"
            else:
                questions.append(stripped)
        questions = [q for q in questions if q]
        if closed and questions:
            return questions[:MAX_QUESTIONS]
    return None


def answered(description: str, questions: list[str], answers: str) -> str:
    """A task's description with the questions it raised and the answers."""
    asked = "\n".join(f"{n}. {q}" for n, q in enumerate(questions, 1))
    return (f"{description.rstrip()}\n\n## You asked, before starting\n{asked}\n\n"
            f"## Answers\n{answers.strip()}\n\nDon't ask again: go ahead with the work.").lstrip()


# --- one summary for a whole plan (R5) --------------------------------------------

STEP_REPORT_CHARS = 1500     # the end of a step's output, when it wrote no SUMMARY block


def plan_summary_brief(description: str, status: str, steps: list[dict]) -> str:
    """The brief for the short run that sums up a settled plan. Each step is
    {"number", "title", "worker", "status", "note", "report"}: the report is the
    step's own summary if it wrote one, else the end of its output."""
    lines = [
        "# Sum up a finished plan for its owner",
        "",
        "You are reporting, not building: do not create, edit or run anything.",
        "Read what each step did and write one short summary of the whole plan, in plain",
        "words for someone who did not watch it run (no code).",
        "",
        "## What the plan was for",
        description.strip(),
        "",
        f"## How it ended: {'every step done' if status == 'done' else 'some steps failed or were stopped'}",
    ]
    for step in steps:
        lines += ["", f"### Step {step['number']}: {step['title']} ({step['worker']}, {step['status']})"]
        if step.get("note"):
            lines.append(f"Note: {step['note']}")
        if step.get("report"):
            lines.append(step["report"].strip())
    lines += ["", "## Answer format",
              "Reply with only this block (a line or two each; write \"nothing\" when there is none):",
              "SUMMARY",
              "Done: what the plan made or changed, as a whole.",
              "Needs you: anything the owner must do, decide or check, including failed steps.",
              "Next: what you recommend doing next.",
              "END SUMMARY"]
    return "\n".join(lines) + "\n"


def step_report(stdout: str | None) -> str:
    """What a plan step reported: its SUMMARY block if it wrote one, else the
    end of its output."""
    found = parse_summary(stdout)
    if found:
        return "\n".join(f"{name}: {text}" for name, text in found.items() if text)
    text = (stdout or "").strip()
    return text if len(text) <= STEP_REPORT_CHARS else "…" + text[-STEP_REPORT_CHARS:]


# --- what leaves the hub: phone messages (R6) --------------------------------------

HIDDEN = "[hidden]"
PHONE_LINE_CHARS = 300      # one summary line or question in a phone message
# One shell argument: quoted parts, escaped characters and plain characters
# run together (-p'two words'rest, bob:two\ words), up to a space or ; & |.
_ARG = r"""(?:"(?:[^"\\]|\\.)*"?|'[^']*'?|\\.|[^\s"'\\;&|])+"""
# The rest of one shell command: it stops at an unquoted ; & | or line end,
# and goes on past a backslash-newline.
_COMMAND_REST = r"""(?:"(?:[^"\\]|\\.)*"?|'[^']*'?|\\[\s\S]|[^\n"'\\;&|])*"""


def _option(flag: str, gap: str) -> re.Pattern:
    """`flag` and its value, plain (-u bob:x, -pX) or the whole option quoted
    ("-pX Y"). Groups: 1 quote, 2 flag, 3 value | 4 flag, 5 value."""
    return re.compile(rf"""\s(?:(["'])({flag}{gap})((?:\\.|(?!\1)[^\\\n])*)\1?|({flag}{gap})({_ARG}))""")


_CURL_U = _option(r"-[A-Za-z]*?u", r"\s*")      # -u, or the last of -su, -sSLu
_MYSQL_P = _option(r"-p", "")


def _hide_value(match: re.Match, user_password: bool = False) -> str:
    """An option from _option() with its value hidden; left alone when it
    has no value, or when `user_password` and the value has no colon."""
    quote = match.group(1) or ""
    flag, value = (match.group(2), match.group(3)) if quote else (match.group(4), match.group(5))
    if not value or (user_password and ":" not in value):
        return match.group(0)
    return f"{match.group(0)[0]}{quote}{flag}{HIDDEN}{quote}"


def _hide_if_colon(match: re.Match) -> str:
    """An option and its argument, the argument hidden if it is user:password."""
    return match.group(1) + HIDDEN if ":" in match.group(2) else match.group(0)


_SECRETS = [
    # A PEM block (private keys, certificates).
    (re.compile(r"-----BEGIN [A-Z ]+-----.*?(?:-----END [A-Z ]+-----|$)", re.DOTALL), HIDDEN),
    # Credentials in a URL: scheme://user:password@host
    (re.compile(r"(\b[a-z][a-z0-9+.-]*://)[^\s/:@]+:[^\s/@]+@", re.IGNORECASE), rf"\1{HIDDEN}@"),
    # An HTTP credential: "Authorization: Bearer <token>", "Basic <token>".
    (re.compile(r"(?i)\b(bearer|basic)(\s+)[A-Za-z0-9._~+/=-]{6,}"), rf"\1\2{HIDDEN}"),
    # name = value / name: value for names that hold secrets, also quoted as in
    # JSON ("password": "a\"b") or Markdown (`API_KEY` = x); the name stays.
    (re.compile(r"(?i)([\"'`]?\b(?:[a-z0-9]+[_-])*(?:password|passwd|pwd|secret|token|api[_-]?key"
                r"|access[_-]?key|private[_-]?key|client[_-]?secret|auth|authorization"
                r"|storepass|keypass|ks[_-]?pass|key[_-]?pass)\b[\"'`]?)"
                r"(\s*[:=]\s*)(\"(?:[^\"\\]|\\.)*\"?|'(?:[^'\\]|\\.)*'?|`[^`]*`?|\S+)"), rf"\1\2{HIDDEN}"),
    # A command-line option that holds a secret, its value after a space:
    # --password "two words", -storepass -dashed; --ks-pass=x is caught above.
    (re.compile(r"(?i)(\s--?(?:[a-z0-9]+[_-])*(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key"
                r"|private[_-]?key|client[_-]?secret|auth|storepass|keypass|ks[_-]?pass|key[_-]?pass)\b)(\s+)"
                r"(\"(?:[^\"\\]|\\.)*\"?|'(?:[^'\\]|\\.)*'?|\S+)"), rf"\1\2{HIDDEN}"),     # even "-x"
    # A whole user:password argument of --user (curl, wget) or of -u inside a
    # curl command; `docker run -u 1000:1000` is left alone.
    (re.compile(rf"(\s--user(?:\s+|=))({_ARG})"), _hide_if_colon),
    (re.compile(rf"\bcurl\b{_COMMAND_REST}"), lambda m: _CURL_U.sub(lambda o: _hide_value(o, True), m.group())),
    # A password stuck to -p inside a MySQL/MariaDB command: mysql -pSECRET.
    # A bare -p (it asks) and -p elsewhere (mkdir -p, tar -pxf) stay.
    (re.compile(rf"(?i)\b(?:mysql|mariadb)[a-z-]*\b{_COMMAND_REST}"),
     lambda m: _MYSQL_P.sub(_hide_value, m.group())),
    # Well-known key formats.
    (re.compile(r"\b(?:sk-[A-Za-z0-9_-]{10,}|sk_(?:live|test)_[A-Za-z0-9]{10,}|gh[pousr]_[A-Za-z0-9]{20,}"
                r"|github_pat_[A-Za-z0-9_]{20,}|xox[abprs]-[A-Za-z0-9-]{10,}|AKIA[0-9A-Z]{16}"
                r"|AIza[0-9A-Za-z_-]{30,}|glpat-[A-Za-z0-9_-]{16,}|hf_[A-Za-z0-9]{20,}"
                r"|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,})"), HIDDEN),
]
# Any other long run of letters and digits mixed (a key, a token, a hash).
_OPAQUE = re.compile(r"[A-Za-z0-9+/_=-]{32,}")


def redact(text: str) -> str:
    """`text` with anything that looks like a secret replaced by [hidden]:
    PEM blocks, credentials in URLs, values of password/token/key settings,
    well-known key formats, and long mixed letter-and-digit strings. A guard,
    not a guarantee: it errs on hiding."""
    for pattern, replacement in _SECRETS:
        text = pattern.sub(replacement, text)
    return _OPAQUE.sub(lambda m: HIDDEN if re.search(r"[0-9]", m.group()) and re.search(r"[A-Za-z]", m.group())
                       else m.group(), text)


def run_summary(run) -> dict[str, str] | None:
    """A finished run's own SUMMARY block, for an agent's run only: a tool run
    (it has a command) or a note never counts, whatever its log says."""
    if run.get("command") or run.get("agent") == "note" or run.get("exit_code") != 0:
        return None
    return parse_summary(run.get("stdout"))


def phone_line(text: str) -> str:
    """One line of agent-written text, safe to send: one line, redacted, cut."""
    line = redact(" ".join((text or "").split()))
    return line if len(line) <= PHONE_LINE_CHARS else line[:PHONE_LINE_CHARS - 1].rstrip() + "…"
