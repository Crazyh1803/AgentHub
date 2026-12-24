"""What a ComfyUI repaint can't do (PS3, .ai/plans/answerable-checks.md).

`z-image-turbo-img2img` paints over a picture and mostly keeps its pose, so
asked for the side view of a character it was given from the front, it draws
the front again (GagaBall run 1157). `problem()` finds such a step from its
prompt, before it runs. It only reads names and words, never the picture, so
its message says what to do when the picture already shows that view.
"""

import re
from collections.abc import Mapping, Sequence
from pathlib import Path

from app.tools.base import ParamError, parse_params

TOOL = "comfyui"
MODEL = "z-image"           # the repainting workflows; another model or a video may turn things
NONE = "none"               # look.NONE: a step that must match no look
STEP = re.compile(r"step:\s*(\d+)")
_WHO = r"(?:\s+(?:him|her|it|them|the \w+))?"
# view -> (what it is called, how a prompt asks for it, how a file or look name says it)
VIEWS = {
    "side": ("from the side",
             r"\bside[- ]?(?:view|on|profile)s?\b|\bsideways\b|\bin profile\b|\bprofile (?:view|facing)\b"
             r"|\bfrom (?:the|his|her|its|one) (?:left |right )?side\b"
             rf"|\b(?:fac(?:e|es|ing)|turn(?:s|ed|ing)?){_WHO} (?:to )?(?:the )?(?:left|right)\b(?! now)",
             {"side", "profile", "left", "right", "east", "west"}),
    "back": ("from behind",
             r"\b(?:back|rear)[- ]view\b|\bfrom (?:behind|the back|the rear)\b"
             rf"|\b(?:fac(?:e|es|ing)|turn(?:s|ed|ing)?){_WHO} away\b",
             {"back", "behind", "rear", "north"}),
    "quarter": ("at a three-quarter angle",
                r"\b(?:three|3)[- /]?(?:quarters?|4)[- ](?:view|angle|profile|turn)\b",
                {"quarter", "34"}),
    "around": ("from other angles",
               r"\bturn[- ]?arounds?\b|\b(?:different|new|another|other) (?:view(?:ing)? ?)?(?:angle|view|direction)s?\b"
               r"|\b(?:four|eight|4|8) (?:directions|views|angles)\b",
               {"turnaround", "views", "directions", "sheet"}),
}


def problem(text: str, step: Mapping, steps: Sequence[Mapping], words: str = "") -> str:
    """Why the hub won't run this ComfyUI step ("" if it will): its
    parameters `text`, or Dan's `words` on them, ask a repaint for a view its
    starting picture doesn't say it has."""
    if step.get("worker") != TOOL:
        return ""
    try:
        params = parse_params(text or "")
    except ParamError:
        return ""
    look = (step.get("look") or "").strip()
    look = "" if look.casefold() == NONE else look
    image, workflow = params.get("image", ""), params.get("workflow", "").lower()
    if not (image or look) or (workflow and MODEL not in workflow):
        return ""
    names, told = [look], ""
    source = STEP.fullmatch(image)
    if source:
        made = next((s for s in steps if s.get("number") == int(source[1])), {})
        names.append(Path(made.get("picked") or "").stem)
        told = f"{made.get('title') or ''}\n{made.get('input') or ''}"
    else:
        names.append(Path(image).stem)
    said = set(re.split(r"[^a-z0-9]+", " ".join(names).lower()))
    for called, asks, name_words in VIEWS.values():
        asked = re.compile(asks, re.I)
        if (asked.search(params.get("prompt", "")) or asked.search(words)) and not (
                said & name_words or asked.search(told)):
            return (f"ComfyUI can't show a picture {called}: it paints over the one it starts from and keeps its pose. "
                    "Get that view drawn first (Gemini can, with your approved picture attached), lock it as an "
                    "approved look, and start from it. If the starting picture already shows that view, leave the "
                    "view out of the prompt")
    return ""
