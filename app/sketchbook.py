"""The Sketchbook project (Dan, 2026-12-02): one-off images by ComfyUI.

A sketch is an ordinary ComfyUI tool run with `out=sketches`. The gallery is
read from the sidecar .json files ComfyUI's tool writes beside each image
(prompt, seed, workflow, images), so nothing new is stored. Deleting this
module removes the Sketchbook page's gallery and buttons, nothing else.
"""

import json
import os
import shutil
import threading
from pathlib import Path

from app.tools.base import ParamError

FOLDER = "sketches"
SEND_TO = Path("assets") / "generated" / "sketchbook"     # in the other project; never assets/final
MAX_COUNT = 4
MAX_SKETCHES = 60       # newest first; older ones stay on disk
IMAGE_TYPES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
_deleting = threading.Lock()      # two deletes never rewrite one sidecar at once


def one_line(text: str) -> str:
    """A prompt fits one name=value line."""
    return " ".join(text.split())


def params(prompt: str, count: int = 1, workflow: str = "") -> str:
    """The ComfyUI tool's parameters for a sketch. Raises ParamError."""
    prompt = one_line(prompt)
    if not prompt:
        raise ParamError("Write what the image should show")
    if not 1 <= count <= MAX_COUNT:
        raise ParamError(f"Make 1 to {MAX_COUNT} images at a time")
    lines = [f"prompt={prompt}", f"out={FOLDER}", f"count={count}"]
    if workflow.strip():
        lines.append(f"workflow={one_line(workflow)}")
    return "\n".join(lines)


def title(prompt: str) -> str:
    words = one_line(prompt)
    return "Sketch: " + (words if len(words) <= 60 else words[:57].rstrip() + "...")


def gallery(folder: Path) -> list[dict]:
    """The sketches, newest first: one per sidecar with an image still on
    disk. Each is {"sidecar", "image", "prompt", "seed", "workflow"} with
    paths relative to the project."""
    found = []
    for sidecar in (folder / FOLDER).glob("*.json"):
        data = _read(sidecar)
        if not data:
            continue
        for rel in data.get("images") or []:
            if _inside(folder, rel):
                found.append((sidecar.stat().st_mtime, {
                    "sidecar": sidecar.relative_to(folder).as_posix(), "image": rel,
                    "prompt": str(data.get("prompt") or ""), "seed": data.get("seed"),
                    "workflow": str(data.get("workflow") or "")}))
    found.sort(key=lambda item: (item[0], item[1]["image"]), reverse=True)
    return [sketch for _, sketch in found[:MAX_SKETCHES]]


def _inside(folder: Path, rel) -> bool:
    """An image file that really is in sketches/ (no absolute path, no "..",
    no link out): a sidecar is only text, so it is never trusted for a path."""
    if not isinstance(rel, str) or Path(rel).suffix.lower() not in IMAGE_TYPES:
        return False
    try:
        sketches = (folder / FOLDER).resolve()
        path = (folder / rel).resolve()
    except (OSError, RuntimeError, ValueError):
        return False
    return path.parent == sketches and path.is_file()


def find(folder: Path, image: str) -> dict | None:
    """The sketch for one image path, or None (never anything outside sketches/)."""
    return next((s for s in gallery(folder) if s["image"] == image), None)


def send(folder: Path, sketch: dict, target: Path) -> list[str]:
    """Copy a sketch's image and sidecar into the target project's
    assets/generated/sketchbook/, never over an existing file. Returns the
    copied paths, relative to the target."""
    out = target / SEND_TO
    out.mkdir(parents=True, exist_ok=True)
    image = folder / sketch["image"]
    stem, number = image.stem, 2
    while (out / f"{stem}{image.suffix}").exists() or (out / f"{stem}.json").exists():
        stem, number = f"{image.stem}_{number}", number + 1
    copied = [out / f"{stem}{image.suffix}"]
    shutil.copy2(image, copied[0])
    if (folder / sketch["sidecar"]).is_file():
        copied.append(out / f"{stem}.json")
        shutil.copy2(folder / sketch["sidecar"], copied[1])
    return [path.relative_to(target).as_posix() for path in copied]


def delete(folder: Path, sketch: dict) -> list[str]:
    """Delete one sketch for good: its image, and its sidecar once no image it
    lists is left (a sidecar from "Images 2" keeps the other one). Returns
    the removed paths, relative to the project."""
    with _deleting:
        sketch = find(folder, sketch["image"])      # again, under the lock: still there, still inside
        if sketch is None:
            return []
        removed = []
        sidecar = folder / sketch["sidecar"]
        if sidecar.resolve().parent != (folder / FOLDER).resolve():
            return []
        (folder / sketch["image"]).unlink()
        removed.append(sketch["image"])
        data = _read(sidecar)
        left = [rel for rel in data.get("images") or [] if rel != sketch["image"]]
        if not any(_inside(folder, rel) for rel in left):
            sidecar.unlink(missing_ok=True)
            removed.append(sketch["sidecar"])
        else:
            data["images"] = left
            temp = sidecar.with_name(sidecar.name + ".tmp")
            temp.write_text(json.dumps(data, indent=2), encoding="utf-8")
            os.replace(temp, sidecar)       # readers see the old file or the new one, never half
        return removed


def prompt_of(answer: str) -> str:
    """The prompt in Qwen's answer: its prompt= line (a fence or a remark
    around it is ignored), or ""."""
    for line in answer.splitlines():
        line = line.strip().strip("`").strip()
        if line.startswith("prompt="):
            return one_line(line.removeprefix("prompt="))
    return ""


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}
