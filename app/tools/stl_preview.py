"""Draws a preview PNG of an STL file in plain Python, with no GPU (v0.3).

OpenSCAD's own PNG export needs an OpenGL offscreen view, which Dan's laptop
does not give it, so the hub draws the preview itself: a fixed three-quarter
view from above, flat shading, a depth buffer, transparent background.
Standard library only (struct, zlib). Not a Tool: the loader skips it.
"""

import math
import struct
import zlib
from pathlib import Path

SIZE = 512                      # pixels, square
MARGIN = 0.08                   # of the image, on each side
TURN_DEG = 30                   # around the vertical axis
TILT_DEG = 30                   # looking down from above
COLOUR = (96, 150, 210)         # the model's base colour (RGB)
AMBIENT = 0.35                  # light that reaches faces turned away
LIGHT = (-0.35, 0.55, 0.76)     # towards the light, in view space (x right, y up, z to viewer)

Vec = tuple[float, float, float]


def read_stl(path: Path) -> list[tuple[Vec, Vec, Vec]]:
    """The triangles of a binary or ASCII STL file."""
    data = path.read_bytes()
    if len(data) >= 84:
        count = struct.unpack_from("<I", data, 80)[0]
        if len(data) == 84 + 50 * count:
            triangles = []
            for i in range(count):
                v = struct.unpack_from("<9f", data, 84 + 50 * i + 12)
                triangles.append((v[0:3], v[3:6], v[6:9]))
            return triangles
    points = [
        tuple(float(n) for n in line.split()[1:4])
        for line in data.decode("ascii", "replace").splitlines()
        if line.lstrip().startswith("vertex")
    ]
    return [tuple(points[i:i + 3]) for i in range(0, len(points) - 2, 3)]


def render_png(stl: Path, png: Path, size: int = SIZE) -> None:
    """Draw the STL to a size x size PNG. Raises ValueError for an empty mesh."""
    triangles = [tuple(_view(p) for p in tri) for tri in read_stl(stl)]
    if not triangles:
        raise ValueError(f"{stl.name} has no triangles")
    xs = [p[0] for tri in triangles for p in tri]
    ys = [p[1] for tri in triangles for p in tri]
    span = max(max(xs) - min(xs), max(ys) - min(ys)) or 1.0
    scale = size * (1 - 2 * MARGIN) / span
    cx, cy = (max(xs) + min(xs)) / 2, (max(ys) + min(ys)) / 2

    pixels = bytearray(size * size * 4)         # RGBA, all transparent
    depth = [-math.inf] * (size * size)
    for a, b, c in triangles:
        shade = _shade(a, b, c)
        if shade is None:
            continue
        colour = bytes(round(channel * shade) for channel in COLOUR) + b"\xff"
        corners = [((p[0] - cx) * scale + size / 2, size / 2 - (p[1] - cy) * scale, p[2]) for p in (a, b, c)]
        _fill(corners, colour, pixels, depth, size)
    _write_png(png, pixels, size)


def _view(p: Vec) -> Vec:
    """Model space (z up) to view space (x right, y up, z towards the viewer)."""
    turn, tilt = math.radians(TURN_DEG), math.radians(TILT_DEG)
    x = p[0] * math.cos(turn) - p[1] * math.sin(turn)
    back = p[0] * math.sin(turn) + p[1] * math.cos(turn)     # away from the viewer
    up = p[2] * math.cos(tilt) + back * math.sin(tilt)
    towards = p[2] * math.sin(tilt) - back * math.cos(tilt)
    return (x, up, towards)


def _shade(a: Vec, b: Vec, c: Vec) -> float | None:
    """Brightness 0..1 of a face from its normal; None for a degenerate one.
    Uses |n . light|, so the winding order of the file does not matter."""
    u = (b[0] - a[0], b[1] - a[1], b[2] - a[2])
    v = (c[0] - a[0], c[1] - a[1], c[2] - a[2])
    n = (u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0])
    length = math.sqrt(n[0] ** 2 + n[1] ** 2 + n[2] ** 2)
    if length == 0:
        return None
    norm = math.sqrt(sum(c * c for c in LIGHT))
    facing = abs(sum(n[i] * LIGHT[i] for i in range(3))) / (length * norm)
    return AMBIENT + (1 - AMBIENT) * facing


def _fill(corners, colour: bytes, pixels: bytearray, depth: list[float], size: int) -> None:
    """Rasterise one triangle with a depth test (nearer = larger z)."""
    (x0, y0, z0), (x1, y1, z1), (x2, y2, z2) = corners
    area = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0)
    if area == 0:
        return
    left, right = max(int(min(x0, x1, x2)), 0), min(int(max(x0, x1, x2)) + 1, size - 1)
    top, bottom = max(int(min(y0, y1, y2)), 0), min(int(max(y0, y1, y2)) + 1, size - 1)
    for py in range(top, bottom + 1):
        sy = py + 0.5
        for px in range(left, right + 1):
            sx = px + 0.5
            w0 = ((x1 - sx) * (y2 - sy) - (x2 - sx) * (y1 - sy)) / area
            w1 = ((x2 - sx) * (y0 - sy) - (x0 - sx) * (y2 - sy)) / area
            w2 = 1 - w0 - w1
            if w0 < 0 or w1 < 0 or w2 < 0:
                continue
            z = w0 * z0 + w1 * z1 + w2 * z2
            i = py * size + px
            if z > depth[i]:
                depth[i] = z
                pixels[i * 4:i * 4 + 4] = colour


def _write_png(path: Path, pixels: bytearray, size: int) -> None:
    rows = b"".join(b"\x00" + bytes(pixels[y * size * 4:(y + 1) * size * 4]) for y in range(size))

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)     # 8-bit RGBA
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
                     + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))
