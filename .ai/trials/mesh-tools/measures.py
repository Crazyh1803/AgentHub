"""Plain-Python measures used by check_blender.py, kept here so they can be
tested without Blender or numpy (test_trial.py). Points are (x, y, z) lists.
"""

import math


def shells(faces: list[list[int]]) -> int:
    """Connected pieces of a mesh, from each face's vertex indices."""
    parent: dict[int, int] = {}

    def find(a: int) -> int:
        while parent.setdefault(a, a) != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for face in faces:
        root = find(face[0])
        for v in face[1:]:
            parent[find(v)] = root
    return len({find(v) for face in faces for v in face})


def split_collision(objects: list[tuple[str, list[float]]], model_size: list[float],
                    tol: float) -> tuple[list[str], list[str]]:
    """(hulls, companions) in a collision file of (name, bounding-box size).
    With Unreal's convention (any UCX_* object), a non-UCX object the size of
    the model is the companion render mesh and is not judged as a hull; every
    other object is a hull and is checked like one."""
    if not any(n.upper().startswith("UCX_") for n, _ in objects):
        return [n for n, _ in objects], []

    def model_sized(size: list[float]) -> bool:
        return max(abs(a - b) / max(b, 1e-9) for a, b in zip(size, model_size)) <= tol

    companions = [n for n, size in objects if not n.upper().startswith("UCX_") and model_sized(size)]
    return [n for n, _ in objects if n not in companions], companions


def _centre(points: list) -> list[float]:
    n = len(points)
    return [sum(p[i] for p in points) / n for i in range(3)]


def clip_motion(frames: list[list], height: float) -> dict:
    """Motion of a clip's sampled points, each frame relative to its own centre,
    so sliding or turning the whole character in place does not count as limb
    motion. `frames[0]` and `frames[-1]` are the clip's exact first and last
    frames. Values are shares of the character's height."""
    centres = [_centre(f) for f in frames]
    rel = [[[p[i] - c[i] for i in range(3)] for p in f] for f, c in zip(frames, centres)]
    loop = max(math.dist(a, b) for a, b in zip(frames[0], frames[-1]))
    limb = max(max(math.dist(a, b) for a, b in zip(rel[0], r)) for r in rel)
    travel = max(math.dist(centres[0], c) for c in centres)
    return {"loop": loop / height, "limb_motion": limb / height, "travel": travel / height}


def overreach(distances: list[float], diag: float) -> float:
    """Share of hull points farther than 5% of the model's diagonal from its
    surface: a hull much bigger than the model scores high."""
    if not len(distances):
        return 1.0
    return sum(1 for d in distances if d > 0.05 * diag) / len(distances)
