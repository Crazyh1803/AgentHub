import struct
import zlib

import pytest

from app.settings import ROOT
from app.tools import load_tools
from app.tools.base import EXIT_BAD_INPUT, ParamError
from app.tools.openscad import OpenSCAD, scad_value
from app.tools.stl_preview import read_stl, render_png

BOX = 'width = 20;\nlabel = "x";\ncube([width, 10, 5]);\n'


@pytest.fixture
def project(tmp_path):
    (tmp_path / "scad").mkdir()
    (tmp_path / "scad" / "box.scad").write_text(BOX, encoding="utf-8")
    return tmp_path


def test_each_scad_file_gets_an_stl_export_with_the_overrides(project):
    (project / "scad" / "lid.scad").write_text("cube(1);\n", encoding="utf-8")

    commands = OpenSCAD().commands({"width": "40"}, project)

    assert commands == [
        ["-o", "stl/box.stl", "-D", "width=40", "scad/box.scad"],
        ["-o", "stl/lid.stl", "-D", "width=40", "scad/lid.scad"],
    ]


def test_file_picks_one_source_and_is_not_a_define(project):
    (project / "scad" / "lid.scad").write_text("cube(1);\n", encoding="utf-8")

    commands = OpenSCAD().commands({"file": "scad/lid.scad"}, project)

    assert commands == [["-o", "stl/lid.stl", "scad/lid.scad"]]


@pytest.mark.parametrize("chosen, problem", [
    ("scad/missing.scad", "does not exist"),
    ("../outside.scad", "inside the project"),
    ("scad/box.txt", "must be a .scad file"),
])
def test_a_bad_file_is_refused(project, chosen, problem):
    with pytest.raises(ParamError, match=problem):
        OpenSCAD().commands({"file": chosen}, project)


def test_no_scad_files_is_bad_input_and_runs_nothing(tmp_path):
    result = OpenSCAD().run("width=40", tmp_path)
    assert result.exit_code == EXIT_BAD_INPUT
    assert "no .scad files in scad/" in result.stderr


@pytest.mark.parametrize("value, source", [
    ("40", "40"), ("-2.5", "-2.5"), ("1e3", "1e3"), ("true", "true"), ("undef", "undef"),
    ("[1, 2, 3]", "[1, 2, 3]"), ('"quoted"', '"quoted"'),
    ("Hello world", '"Hello world"'), ('say "hi"', '"say \\"hi\\""'),
])
def test_values_become_openscad_source(value, source):
    assert scad_value(value) == source


def test_capabilities_can_point_at_the_program(tmp_path):
    caps = tmp_path / "capabilities.yaml"
    caps.write_text("openscad:\n  executable: C:/Tools/OpenSCAD/openscad.com\n", encoding="utf-8")
    assert load_tools(caps)["openscad"].executable.replace("\\", "/") == "C:/Tools/OpenSCAD/openscad.com"
    assert load_tools()["openscad"].executable == "openscad"


CUBE_STL = """solid cube
facet normal 0 0 1
outer loop
vertex 0 0 10
vertex 10 0 10
vertex 10 10 10
endloop
endfacet
facet normal 0 -1 0
outer loop
vertex 0 0 0
vertex 10 0 0
vertex 10 0 10
endloop
endfacet
endsolid cube
"""


def test_preview_is_drawn_from_an_ascii_or_binary_stl(tmp_path):
    ascii_stl = tmp_path / "a.stl"
    ascii_stl.write_text(CUBE_STL, encoding="ascii")
    triangles = read_stl(ascii_stl)
    assert len(triangles) == 2

    binary_stl = tmp_path / "b.stl"
    body = b"".join(struct.pack("<12fH", 0, 0, 0, *(c for p in tri for c in p), 0) for tri in triangles)
    binary_stl.write_bytes(b"\0" * 80 + struct.pack("<I", 2) + body)
    assert read_stl(binary_stl) == triangles

    png = tmp_path / "a.png"
    render_png(ascii_stl, png, size=64)
    data = png.read_bytes()
    assert data.startswith(b"\x89PNG")
    assert struct.unpack(">II", data[16:24]) == (64, 64)
    pixels = zlib.decompress(data[data.index(b"IDAT") + 4:])
    assert b"\xff" in pixels                     # something opaque was drawn


def test_an_empty_stl_has_no_preview(tmp_path):
    empty = tmp_path / "e.stl"
    empty.write_text("solid e\nendsolid e\n", encoding="ascii")
    with pytest.raises(ValueError, match="no triangles"):
        render_png(empty, tmp_path / "e.png")


def test_real_openscad_renders_stl_and_png(project):
    """Uses the OpenSCAD set in config/capabilities.yaml; skipped without one."""
    tool = load_tools(ROOT / "config" / "capabilities.yaml")["openscad"]
    if not tool.available():
        pytest.skip("OpenSCAD is not installed")

    result = tool.run("width=40\nlabel=Hi there", project)

    assert result.exit_code == 0, result.stderr
    stl = (project / "stl" / "box.stl").read_text(encoding="utf-8")
    assert "vertex 40 " in stl                      # the override, not the file's 20
    png = (project / "stl" / "box.png").read_bytes()
    assert png.startswith(b"\x89PNG")
