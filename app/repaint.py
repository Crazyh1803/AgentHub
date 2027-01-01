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
MODEL = "z-image"           # the repainting workflows; another model or a video may turn things (flux2-klein-edit does, PM1)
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
    "front": ("from the front",
              r"\bfront[- ]?(?:view|on|facing)s?\b|\bfrom (?:the )?front\b"
              rf"|\bfac(?:e|es|ing){_WHO} (?:the )?(?:viewer|camera|front|forwards?)\b",
              {"front"}),
}
TOWARD = re.compile(rf"\b(?:fac(?:e|es|ing)|turn(?:s|ed|ing)?){_WHO} (?:to )?(?:the )?(left|right)\b(?! now)", re.I)
WAYS = {"left": {"left", "west"}, "right": {"right", "east"}}
VIEW_WORDS = set().union(*(words for _, _, words in VIEWS.values()))


def problem(text: str, step: Mapping, steps: Sequence[Mapping], words: str = "",
            source: str = "") -> str:
    """Why the hub won't run this ComfyUI step ("" if it will): its
    parameters `text`, or Dan's `words` on them, ask a repaint for a view its
    starting picture doesn't say it has. `source` is the picture it will really
    start from, once known: its name decides if it names a view; else the look
    or the step that made it does."""
    if step.get("worker") != TOOL:
        return ""
    try:
        params = parse_params(text or "")
    except ParamError:
        return ""
    look = (step.get("look") or "").strip()
    look = "" if look.casefold() == NONE else look
    image, workflow = params.get("image", ""), params.get("workflow", "").lower()
    if not (image or look) or MODEL not in workflow:       # none named: the hub's edit workflow, which can
        return ""
    told, earlier = "", STEP.fullmatch(image)
    if earlier:
        made = next((s for s in steps if s.get("number") == int(earlier[1])), {})
        source = source or made.get("picked") or ""
        told = f"{made.get('title') or ''}\n{made.get('input') or ''}"
    else:
        source = source or image
    said = _words(Path(source).stem)
    if said & VIEW_WORDS:
        told = ""
    else:
        said |= _words(look)
    for view, (called, asks, name_words) in VIEWS.items():
        asked = re.compile(asks, re.I)
        if not (asked.search(params.get("prompt", "")) or asked.search(words)):
            continue
        if view == "front" and not said & VIEW_WORDS:
            continue        # most pictures are from the front, and few names say so
        shown = said & name_words or asked.search(told)
        if shown and view == "side" and _other_way(f"{params.get('prompt', '')}\n{words}", said, told):
            shown, called = False, "facing the other way"
        if not shown:
            return (f"ComfyUI can't show a picture {called}: it paints over the one it starts from and keeps its pose. "
                    "Set workflow=flux2-klein-edit, which can show a standing character from another side, with the "
                    "prompt saying what to change. If the starting picture already shows that view, leave the "
                    "view out of the prompt")
    return ""


def _other_way(asked: str, said: set[str], told: str) -> bool:
    """Whether it asks for the side view that faces the opposite way."""
    wanted = {way.lower() for way in TOWARD.findall(asked)}
    has = {way for way, names in WAYS.items() if said & names} or {way.lower() for way in TOWARD.findall(told)}
    return bool(wanted and has and not wanted & has)


def _words(name: str) -> set[str]:
    return set(re.split(r"[^a-z0-9]+", name.lower()))
