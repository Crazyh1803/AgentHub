"""A better try at a picture Dan doesn't like (PM3, .ai/plans/picture-makers.md).

He never writes a ComfyUI prompt. He says what is wrong in plain words, or
only that he doesn't like it, and an agent that can see looks at the picture,
the one it started from, the approved look and what was tried before, then
writes the next settings. `picture_helpers` in config/planner.yaml names the
agents, first choice first; with none, Qwen rewrites the settings from his
words alone (app/tool_rewrite.py).

The agent works in a folder of its own that holds only copies of those
pictures, so nothing it does there can touch the project.
"""

import re
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from app.adapters.base import RunResult
from app.procs import NO_WINDOW

BETTER = "I don't like this one. Work out what is wrong with it, and make a better one."
TIMEOUT_S = 300             # the graphics card waits meanwhile
MAX_MADE, MAX_LOOKS, MAX_TRIES = 4, 3, 4
IMAGES = (".png", ".jpg", ".jpeg", ".webp")
MAY_CHANGE = ("prompt", "workflow", "seed", "count", "strength")     # never where it starts from or saves to
SAID = re.compile(r"^\W*(wrong|change|cannot)\W*:\W*(.+)$", re.I | re.M)
SEEN = {"wrong": "What was wrong", "change": "What it changed"}
GUIDE = """\
- flux2-klein-edit: starts from image= and does what the prompt says to it. The prompt is an instruction:
  what to change, then what to keep ("Change his shirt to green. Keep everything else exactly the same: same
  pose, same pixel art with large square pixels, same dark outline"). Good at new hair, clothes, colours, body
  build, turning a boy into a girl, and showing a standing character from the side or from behind. Poor at a
  body in motion: it puts the same leg in front every time and smooths pixel art. No strength. Its results
  stand on plain magenta on purpose, which is cut out later: never ask for a transparent background.
- z-image-turbo: draws from text alone, with no image=. The prompt describes the whole picture. Good for a new
  thing, a background or a texture. It never matches art that exists.
- z-image-turbo-img2img: paints over image= and keeps its pose and view. The prompt describes the whole
  picture. strength 0.5-0.8, higher moves further away. Good for a rough idea or a background; it ignores small
  colour changes and can turn a character into someone else.
- wan22-i2v: a short video that starts from image=."""


@dataclass
class Pictures:
    """What the agent looks at. `tries` is one text for each earlier try."""
    made: Sequence[Path] = ()
    start: Path | None = None
    looks: Sequence[Path] = ()
    tries: Sequence[str] = ()
    root: Path | None = None        # the project: no link or ../ may show a file outside it

    def named(self) -> list[tuple[str, Path]]:
        """(name in the agent's folder, file), pictures that are there only."""
        found = [(f"made_{i}", path) for i, path in enumerate(self.made[:MAX_MADE], 1)]
        found += [("start", self.start)] if self.start else []
        found += [(f"look_{i}", path) for i, path in enumerate(self.looks[:MAX_LOOKS], 1)]
        return [(name + path.suffix.lower(), path) for name, path in found
                if path.suffix.lower() in IMAGES and path.is_file()
                and (self.root is None or path.resolve().is_relative_to(self.root.resolve()))]


def brief(words: str, settings: str, pictures: Pictures, names: Sequence[str]) -> str:
    """What the agent is asked. `names` are the files in its folder."""
    about = {"made": "what ComfyUI made last, which he doesn't like", "start": "the picture it started from",
             "look": "an approved look: how it must look"}
    lines = ["# Task: write better settings for a picture",
             "ComfyUI, a local picture maker, drew something the owner doesn't like. He doesn't write prompts: "
             "that is your job. Open and look at the pictures in this folder, work out what went wrong, and write "
             "the settings for the next try. Don't draw, edit or save anything yourself.",
             "", "## The pictures", *([f"- {name}: {about[name.split('_')[0].split('.')[0]]}" for name in names]
                                       or ["(none can be shown; go by the settings)"]),
             "", "## What he says", words.strip(),
             "", "## The settings of the last try", settings.strip()]
    if pictures.tries:
        lines += ["", "## Tried before that, and not good enough", *pictures.tries[-MAX_TRIES:],
                  "Don't repeat what already failed: say it another way, or use another workflow."]
    lines += ["", "## The workflows", GUIDE, "",
              "## Answer", "Reply with only these lines, each on one line, with no fence:",
              "wrong: one plain sentence on what is wrong with the picture, for someone who isn't technical",
              "change: one plain sentence on what the next try does differently",
              "then the settings that change, as name=value: " + ", ".join(MAY_CHANGE) + ". Always give the whole "
              "prompt. image=, out= and name= stay as they are. One prompt draws one thing.",
              "If no workflow can do what he asks (a running pose, say), reply only with:",
              "cannot: one plain sentence saying why"]
    return "\n".join(lines) + "\n"


def ask(adapter, words: str, settings: str, pictures: Pictures) -> RunResult:
    """One agent's answer, from a folder with copies of the pictures."""
    with tempfile.TemporaryDirectory(prefix="hub-picture-", ignore_cleanup_errors=True) as temp:
        folder, names = Path(temp), []
        for name, path in pictures.named():
            shutil.copyfile(path, folder / name)
            names.append(name)
        git = shutil.which("git")       # Codex only runs in a git folder
        if git:
            subprocess.run([git, "init", "-q"], cwd=folder, capture_output=True, timeout=20, creationflags=NO_WINDOW)
        return adapter.run(brief(words, settings, pictures, names), folder)


def said(answer: str) -> dict[str, str]:
    """Its plain sentences: wrong, change, cannot (those it gave), one line each."""
    return {kind.lower(): " ".join(text.split())[:300] for kind, text in SAID.findall(answer)}


def report(answer: str) -> list[str]:
    """Those sentences for the run's record, where `seen()` finds them."""
    told = said(answer)
    return [f"{label}: {told[kind]}" for kind, label in SEEN.items() if told.get(kind)]


def seen(command: str | None) -> list[str]:
    """What a run's record says was wrong and changed, for the pages."""
    return [line for line in (command or "").splitlines() if line.startswith(tuple(f"{v}: " for v in SEEN.values()))]
