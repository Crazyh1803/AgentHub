import json
import sys

import pytest

from app.settings import ROOT
from app.tools import load_tools
from app.tools.base import EXIT_BAD_INPUT, ParamError
from app.tools.creality_print import CrealityPrint


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def slicer(tmp_path):
    system, user = tmp_path / "system", tmp_path / "user"
    write(system / "machine" / "K1 SE.json", {"type": "machine", "name": "K1 SE", "inherits": "common"})
    write(system / "process" / "0.20mm.json",
          {"type": "process", "name": "0.20mm", "inherits": "process_common", "layer_height": "0.2",
           "compatible_printers": ["K1 SE"]})
    write(system / "filament" / "PLA.json", {"type": "filament", "name": "PLA", "nozzle_temperature": ["220"]})
    write(user / "process" / "Trees.json",
          {"name": "Trees", "from": "User", "inherits": "0.20mm", "support_type": "tree(auto)"})
    write(user / "process" / "Trees fine.json",
          {"name": "Trees fine", "from": "User", "inherits": "Trees", "layer_height": "0.12"})
    tool = CrealityPrint()
    tool.configure({"profiles": str(system), "user_profiles": str(user),
                    "machine": "K1 SE", "process": "0.20mm", "filament": "PLA"})
    return tool


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "project"
    (folder / "stl").mkdir(parents=True)
    (folder / "stl" / "bracket.stl").write_text("solid b\nendsolid b\n", encoding="ascii")
    return folder


def test_each_stl_is_sliced_with_the_default_presets(slicer, project, tmp_path):
    [command] = slicer.commands({}, project)

    system = (tmp_path / "system").as_posix()
    assert command == [
        "--cli", "--slice", "0", "--need-gcode-file",
        "--load-settings", f"{system}/machine/K1 SE.json;{system}/process/0.20mm.json",
        "--load-filaments", f"{system}/filament/PLA.json",
        "--outputdir", "gcode/bracket", "stl/bracket.stl",
    ]


def test_a_user_preset_is_merged_onto_its_parents(slicer, project):
    [command] = slicer.commands({"process": "Trees fine"}, project)

    process_file = command[command.index("--load-settings") + 1].split(";")[1]
    merged = json.loads(open(process_file, encoding="utf-8").read())
    assert merged["name"] == "Trees fine"
    assert merged["type"] == "process"                  # the CLI refuses a preset without it
    assert merged["layer_height"] == "0.12"             # its own setting wins
    assert merged["support_type"] == "tree(auto)"       # from the user parent
    assert merged["compatible_printers"] == ["K1 SE"]   # from the system preset
    assert merged["inherits"] == "process_common"       # the system preset's own parent
    assert "from" not in merged


@pytest.mark.parametrize("params, problem", [
    ({"infill": "20"}, "Unknown parameter infill"),
    ({"filament": "Unobtainium"}, "no filament preset named 'Unobtainium'"),
    ({"file": "stl/missing.stl"}, "does not exist"),
])
def test_bad_input_is_refused(slicer, project, params, problem):
    with pytest.raises(ParamError, match=problem):
        slicer.commands(params, project)


def test_no_stl_files_says_to_run_openscad_first(slicer, tmp_path):
    result = slicer.run("", tmp_path)
    assert result.exit_code == EXIT_BAD_INPUT
    assert "run openscad first" in result.stderr


class FakeSlicer(CrealityPrint):
    """Python stands in for Creality Print: writes plate_1.gcode into the
    --outputdir it was given, like the real CLI."""

    executable = sys.executable
    script = ("import pathlib, sys; out = pathlib.Path(sys.argv[1]); "
              "(out / 'plate_1.gcode').write_text('; sliced ' + sys.argv[2])")

    def commands(self, params, workdir):
        return [["-c", self.script, args[-2], args[-1]] for args in super().commands(params, workdir)]


def test_the_gcode_is_moved_to_gcode_name_and_the_work_folder_removed(slicer, project):
    fake = FakeSlicer()
    fake.__dict__.update(slicer.__dict__)

    result = fake.run("", project)

    assert result.exit_code == 0, result.stderr
    assert (project / "gcode" / "bracket.gcode").read_text() == "; sliced stl/bracket.stl"
    assert not (project / "gcode" / "bracket").exists()
    assert "G-code: gcode/bracket.gcode" in result.stdout


def test_a_slice_that_makes_no_gcode_fails(slicer, project):
    class Silent(FakeSlicer):
        script = "pass"

    fake = Silent()
    fake.__dict__.update(slicer.__dict__)
    result = fake.run("", project)
    assert result.exit_code == 1
    assert "No G-code was made for bracket.stl" in result.stderr
    assert not (project / "gcode" / "bracket").exists()


def test_real_creality_print_slices_an_stl(tmp_path):
    """Uses Creality Print as set in config/capabilities.yaml; skipped without it."""
    tool = load_tools(ROOT / "config" / "capabilities.yaml")["creality_print"]
    if not tool.available():
        pytest.skip("Creality Print is not installed")
    (tmp_path / "scad").mkdir()
    (tmp_path / "scad" / "cube.scad").write_text("cube([20, 20, 4]);\n", encoding="utf-8")
    openscad = load_tools(ROOT / "config" / "capabilities.yaml")["openscad"]
    if not openscad.available():
        pytest.skip("OpenSCAD is not installed")
    assert openscad.run("", tmp_path).exit_code == 0

    result = tool.run("", tmp_path)

    assert result.exit_code == 0, result.stderr[-2000:]
    gcode = (tmp_path / "gcode" / "cube.gcode").read_text(encoding="utf-8", errors="replace")
    assert "; printer_settings_id = Creality K1 SE 0.4 nozzle" in gcode
    assert "G1 " in gcode
