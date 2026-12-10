"""The Sketchbook project (Dan, 2026-12-02): one-off images by ComfyUI.

A sketch is an ordinary ComfyUI tool run with `out=sketches`. The gallery is
read from the sidecar .json files ComfyUI's tool writes beside each image
(prompt, seed, workflow, images), so nothing new is stored. Deleting this
module removes the Sketchbook page's gallery and buttons, nothing else.
"""

import json
import shutil
from pathlib import Path

from app.tools.base import ParamError

FOLDER = "sketches"
SEND_TO = Path("assets") / "generated" / "sketchbook"     # in the other project; never assets/final
MAX_COUNT = 4
MAX_SKETCHES = 60       # newest first; older ones stay on disk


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
            if isinstance(rel, str) and (folder / rel).is_file():
                found.append((sidecar.stat().st_mtime, {
                    "sidecar": sidecar.relative_to(folder).as_posix(), "image": rel,
                    "prompt": str(data.get("prompt") or ""), "seed": data.get("seed"),
                    "workflow": str(data.get("workflow") or "")}))
    found.sort(key=lambda item: (item[0], item[1]["image"]), reverse=True)
    return [sketch for _, sketch in found[:MAX_SKETCHES]]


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
    removed = []
    image = folder / sketch["image"]
    if image.is_file():
        image.unlink()
        removed.append(sketch["image"])
    sidecar = folder / sketch["sidecar"]
    data = _read(sidecar)
    left = [rel for rel in data.get("images") or [] if isinstance(rel, str) and rel != sketch["image"]]
    if not any((folder / rel).is_file() for rel in left):
        if sidecar.is_file():
            sidecar.unlink()
            removed.append(sketch["sidecar"])
    else:
        data["images"] = left
        sidecar.write_text(json.dumps(data, indent=2), encoding="utf-8")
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
