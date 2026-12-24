"""Plain words to a tool's name=value parameters, by Qwen (v0.4, Dan 2026-11-30).

A tool run takes name=value lines. A follow-up such as "make this look
more like a walker and less like a chair" is not that, so the task form
offers "Rewrite with Qwen": Qwen (local, free) gets the tool's own help,
the parameters the followed run used and your words, and answers with new
lines. The hub keeps every parameter Qwen leaves out, so a follow-up keeps
its count, out, name... You see the result in the description and send it
yourself; nothing runs on Qwen's word alone.

Pure functions: app/main.py runs Qwen and shows the result.
"""

from app.tools.base import ParamError, parse_params

NOT_DRAWN = "Your change was not drawn."    # PS1: how such a run's error starts
ASKED = "# asked: "          # the first line of a rewrite: what you wrote (parse_params skips it)


def is_params(text: str) -> bool:
    """True if the text is already name=value lines (or empty)."""
    try:
        parse_params(text)
    except ParamError:
        return False
    return True


def previous_params(brief_text: str) -> str:
    """The parameters a tool run used: its brief file, without our comment."""
    return "\n".join(line for line in brief_text.splitlines() if not line.startswith(ASKED)).strip()


def rewrite_brief(tool: str, tool_help: str, previous: str, request: str) -> str:
    """Qwen's brief: the tool's help, the last parameters and the request."""
    parts = [
        f"# Task: write the parameters for the {tool} tool",
        "Turn the request below into the tool's parameters.",
        "## Rules\n"
        "- Reply with only name=value lines, one per line: no fence, no other text.\n"
        "- Give only the parameters that change; the others stay as they were.\n"
        "- Use only parameter names from the tool's help.\n"
        "- A prompt for an image describes the picture itself: what is in it and how it "
        "looks. Image models don't follow instructions, comparisons or negatives such as "
        "\"more like a walker, less like a chair\". Rewrite the whole prompt and name at "
        "least three visible parts or features that make it look the way the request asks. Example: "
        "asked \"more like a truck, less like a car\" for \"a small red car\", write "
        "\"a small red pickup truck, tall boxy cab, open cargo bed at the back, big chunky "
        "wheels\".\n"
        "- Keep what the request doesn't change: the style, the view, the background.",
        f"## The tool's help\n{tool_help.strip()}",
    ]
    if previous.strip():
        parts.append(f"## The parameters the last run used\n{previous.strip()}")
    parts.append(f"## The request\n{request.strip()}")
    return "\n\n".join(parts) + "\n"


def changes(answer: str, previous: str, allowed: tuple[str, ...]) -> dict[str, str]:
    """PS1: the `allowed` parameters Qwen's answer changes. `strength` only
    counts with a starting picture. Raises ParamError if nothing changes; the
    same settings with no seed are another try."""
    before, said = parse_params(previous), {}
    for line in answer.splitlines():
        line = line.strip().strip("`")
        if line and is_params(line):
            said |= parse_params(line)
    said = {name: value for name, value in said.items()
            if name in allowed and value and (name != "strength" or before.get("image"))}
    if not said or (before.get("seed") and all(before.get(name) == value for name, value in said.items())):
        raise ParamError("it found nothing to change")
    return said


def apply(text: str, changed: dict[str, str], drop: tuple[str, ...] = ()) -> str:
    """The parameters with the changed ones replaced or added, without `drop`."""
    return "\n".join(f"{name}={value}" for name, value in (parse_params(text) | changed).items() if name not in drop)


def merge(previous: str, answer: str, request: str) -> str:
    """The new description: the last parameters with Qwen's changes on top,
    under a `# asked:` line. Lines in Qwen's answer that aren't name=value
    (a fence, a remark) are ignored. Raises ParamError if none are."""
    params = parse_params(previous) if previous.strip() and is_params(previous) else {}
    changed = {}
    for line in answer.splitlines():
        line = line.strip().strip("`")
        if line and is_params(line):
            changed |= parse_params(line)
    if not changed:
        raise ParamError("Qwen's answer had no name=value lines")
    params |= changed
    asked = " ".join(request.split())
    return "\n".join([ASKED + asked, *(f"{name}={value}" for name, value in params.items())])
