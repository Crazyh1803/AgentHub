"""Blind copies of a task's contact sheets, and the AI judge (MT4).

    python judge_ai.py blind <task>     copy sheets to blind/<task>/ under codes
    python judge_ai.py score <task>     the AI judge scores every blind sheet

Each arm of a task gets a random letter (A or B) and each run a number, so a
sheet is `A-3.png`; blind/<task>/key.json maps codes back to runs and is
never shown to a judge. The AI judge (judge_model in tasks.yaml) sees one
sheet and the task's brief at a time, with only the Read tool, and answers
with a 1-5 score and a reason; scores go to blind/<task>/ai_scores.json.
"""

import json
import random
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from trial import RUNS, claude_command, config  # noqa: E402

BLIND = HERE / "blind"
SMOKE_FROM = 99           # run numbers from here up are smoke tests

PROMPT = """You are judging a 3D model made for this brief:

---
{brief}
---

Read the image `{image}`. It is a contact sheet of the result: {layout}
Judge only what the pictures show: does it look like what the brief asks
for, is the shape clean and believable, are there visible defects (holes,
spikes, missing parts, stretched or broken geometry)? Do not guess at sizes
you cannot see.

Reply with only JSON on one line: {{"score": <1-5>, "why": "<one sentence>"}}
(5 = exactly what was asked, clean; 3 = recognisable with clear flaws;
1 = wrong or broken)."""

LAYOUT = {"part": "front, side, top and three-quarter views.",
          "condition": "top row LOD0 front, side, top, three-quarter; bottom row LOD1, LOD2, "
                       "then the collision hulls (one colour each) front and three-quarter.",
          "rig": "top row six frames of the idle clip, bottom row six frames of the walk clip."}


def task_runs(task: str) -> list[Path]:
    """The task's trial runs; smoke runs (number 99 and up) are left out."""
    return sorted(p for p in RUNS.glob(f"{task}-*")
                  if p.name.rsplit("-", 2)[0] == task and int(p.name.rsplit("-", 1)[1]) < SMOKE_FROM)


def blind(task: str) -> dict:
    cfg = config()
    arms = list(cfg["tasks"][task]["arms"])
    rng = random.Random(f"mesh-tools-{task}")
    letters = dict(zip(arms, rng.sample("AB", 2)))
    out = BLIND / task
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    key = {}
    counters = {a: 0 for a in arms}
    runs = [r for r in task_runs(task) if (r / "sheet.png").exists()]
    rng.shuffle(runs)
    for run in runs:
        arm = run.name.rsplit("-", 2)[1]
        counters[arm] += 1
        code = f"{letters[arm]}-{counters[arm]}"
        shutil.copy2(run / "sheet.png", out / f"{code}.png")
        key[code] = run.name
    (out / "key.json").write_text(json.dumps({"arms": letters, "codes": key}, indent=2), encoding="utf-8")
    print(f"{task}: {len(key)} sheets in {out}")
    return key


def parse_score(text: str) -> dict:
    start, end = text.find("{"), text.rfind("}")
    try:
        got = json.loads(text[start:end + 1])
        score = int(got["score"])
        return {"score": score if 1 <= score <= 5 else None, "why": str(got.get("why", ""))}
    except (ValueError, KeyError, TypeError):
        return {"score": None, "why": f"unreadable reply: {text[:200]}"}


@contextmanager
def judge_folder(sheet: Path):
    """A fresh folder outside the repo holding only this sheet, as `sheet.png`:
    the judge (whose file tools are confined to its folder) can't see the key,
    the code or any other run's sheet."""
    folder = Path(tempfile.mkdtemp(prefix="mesh-judge-"))
    try:
        shutil.copy2(sheet, folder / "sheet.png")
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def score(task: str) -> None:
    cfg = config()
    spec = cfg["tasks"][task]
    out = BLIND / task
    brief = (HERE / "briefs" / spec["brief"]).read_text(encoding="utf-8").strip()
    command = claude_command(cfg, "none", model=cfg["judge_model"])
    command[command.index("stream-json")] = "json"
    command.remove("--verbose")
    command[command.index("--tools") + 1] = "Read"
    i = command.index("--allowedTools")
    del command[i:i + 2]
    scores = {}
    for sheet in sorted(out.glob("*-*.png")):
        prompt = PROMPT.format(brief=brief, image="sheet.png", layout=LAYOUT[spec["kind"]])
        with judge_folder(sheet) as folder:
            done = subprocess.run(command, input=prompt, cwd=folder, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=600)
        try:
            reply = json.loads(done.stdout).get("result", "")
        except json.JSONDecodeError:
            reply = done.stdout
        scores[sheet.stem] = parse_score(reply)
        print(sheet.stem, scores[sheet.stem])
    (out / "ai_scores.json").write_text(json.dumps(scores, indent=2), encoding="utf-8")


if __name__ == "__main__":
    what, task = sys.argv[1], sys.argv[2]
    {"blind": blind, "score": score}[what](task)
