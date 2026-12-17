"""Plain-Python measures used by check_blender.py, kept here so they can be
tested without Blender or numpy (test_trial.py). Points are (x, y, z) lists.
"""

import math


def shells(faces: list[list[int]]) -> int:
    """Solid pieces of a mesh, from each face's vertex indices. Faces join only
    through a shared edge, so two solids touching at one corner stay two."""
    parent = list(range(len(faces)))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    first_face: dict[tuple[int, int], int] = {}
    for i, face in enumerate(faces):
        for a, b in zip(face, face[1:] + face[:1]):
            edge = (min(a, b), max(a, b))
            if edge in first_face:
                parent[find(i)] = find(first_face[edge])
            else:
                first_face[edge] = i
    return len({find(i) for i in range(len(faces))})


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


def clip_motion(frames: list[list], height: float, pairs: int = 3000, seed: int = 7) -> dict:
    """Motion of a clip's sampled points, as shares of the character's height.
    `frames[0]` and `frames[-1]` are the clip's exact first and last frames.
      loop        largest point move between the first and last frame
      limb_motion largest change of a distance between two points: moving,
                  turning or sliding the whole character in one piece changes
                  no distance, so only real deformation (limbs) counts
      travel      how far the points' centre moves"""
    import random
    n = len(frames[0])
    rng = random.Random(seed)
    pick = [(rng.randrange(n), rng.randrange(n)) for _ in range(pairs)] if n > 1 else []
    base = [math.dist(frames[0][i], frames[0][j]) for i, j in pick]
    limb = max((abs(math.dist(f[i], f[j]) - d) for f in frames for (i, j), d in zip(pick, base)), default=0.0)
    centres = [[sum(p[k] for p in f) / n for k in range(3)] for f in frames]
    return {"loop": max(math.dist(a, b) for a, b in zip(frames[0], frames[-1])) / height,
            "limb_motion": limb / height,
            "travel": max(math.dist(centres[0], c) for c in centres) / height}


def sample_triangles(tris: list[tuple], count: int, seed: int = 3) -> list[list[float]]:
    """`count` points spread over triangles ((a, b, c) corner points) by area,
    so a big face bridging a gap gets its share of samples."""
    import random
    areas = []
    for a, b, c in tris:
        u = [b[k] - a[k] for k in range(3)]
        v = [c[k] - a[k] for k in range(3)]
        cross = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]]
        areas.append(math.hypot(*cross) / 2)
    if not tris or sum(areas) <= 0:
        return []
    rng = random.Random(seed)
    out = []
    for a, b, c in rng.choices(tris, weights=areas, k=count):
        r1, r2 = rng.random(), rng.random()
        if r1 + r2 > 1:
            r1, r2 = 1 - r1, 1 - r2
        out.append([a[k] + r1 * (b[k] - a[k]) + r2 * (c[k] - a[k]) for k in range(3)])
    return out


def overreach(distances: list[float], diag: float) -> float:
    """Share of hull surface points (sample_triangles) farther than 5% of the
    model's diagonal from its surface: a hull much bigger than the model, or
    one bridging a deep gap, scores high."""
    if not len(distances):
        return 1.0
    return sum(1 for d in distances if d > 0.05 * diag) / len(distances)
