import json
import struct

import pytest

from app.adapters.base import make_result
from app.settings import ROOT
from app.tools import hullyeah as hy
from app.tools import load_tools
from app.tools.base import EXIT_BAD_INPUT
from app.tools.hullyeah import Hullyeah, asset_name, keep_only_hulls, triangle_count


@pytest.fixture
def project(tmp_path):
    (tmp_path / "assets" / "models" / "raw").mkdir(parents=True)
    (tmp_path / "assets" / "models" / "raw" / "troll.glb").write_bytes(b"x")
    (tmp_path / "assets" / "models" / "crate.glb").write_bytes(b"x")
    (tmp_path / "assets" / "models" / "crate_collision.glb").write_bytes(b"x")
    return tmp_path


def test_full_mode_runs_the_recipe_on_each_raw_mesh(project):
    [args] = Hullyeah().commands({"tris": "3000"}, project)

    assert args[:4] == ["eval", "--json", "-q", "-e"]
    script = args[4]
    assert script.startswith('troll = load("assets/models/raw/troll.glb")')
    assert "voxel_remesh(res=200" in script and "decimate(tris=3000)" in script
    assert "bake_maps(res=1024" in script and "lod(0.5, 0.25)" in script
    assert "decompose(max_hulls=32" in script
    assert args[5:] == ["--glb", "assets/models/troll.glb", "--render", "assets/previews/troll.png"]


def test_collision_mode_writes_hulls_beside_each_finished_model(project):
    commands = Hullyeah().commands({"mode": "collision", "hulls": "12"}, project)

    assert len(commands) == 1           # crate_collision.glb is an output, not a model
    args = commands[0]
    assert args[4] == 'crate = load("assets/models/crate.glb") | decompose(max_hulls=12, concavity=0.05, ' \
                      'max_verts=32, per_part=false)'
    assert "decimate" not in args[4] and "lod(" not in args[4]
    assert args[5:] == ["--glb", ".hullyeah-run-*/crate_collision.glb",
                        "--render", "assets/previews/crate_collision.png"]


@pytest.mark.parametrize("params, message", [
    ({"mode": "fast"}, "mode=fast must be full or collision"),
    ({"tris": "50"}, "tris must be 100 to 200000"),
    ({"mode": "collision", "tris": "500"}, "Unknown parameter tris: use file, mode or hulls"),
    ({"file": "../x.glb"}, "inside the project"),
    ({"file": "assets/models/crate.glb"}, "is where full mode writes its result"),
])
def test_bad_parameters_are_refused(project, params, message):
    result = Hullyeah().run("\n".join(f"{k}={v}" for k, v in params.items()), project)
    assert result.exit_code == EXIT_BAD_INPUT
    assert message in result.stderr


def _inspect_says(monkeypatch, stdout, exit_code=0):
    calls = []

    def fake(name, executable, args, workdir, timeout_s, *a, **k):
        calls.append(args)
        if args[0] == "inspect":
            return make_result(name, hy.datetime.now(hy.timezone.utc), exit_code, stdout, "")
        return make_result(name, hy.datetime.now(hy.timezone.utc), 0, "ok", "")

    monkeypatch.setattr(hy, "run_command", fake)
    monkeypatch.setattr("app.tools.base.run_command", fake)
    return calls


def test_a_mesh_over_the_cap_is_refused_and_mesh_finish_named(project, monkeypatch):
    calls = _inspect_says(monkeypatch, json.dumps({"tris": 2_400_000}))

    result = Hullyeah().run("", project)

    assert result.exit_code == EXIT_BAD_INPUT
    assert "2,400,000 triangles" in result.stderr and "mesh_finish" in result.stderr
    assert [c[0] for c in calls] == ["inspect"]          # nothing was run


def test_the_cap_comes_from_capabilities(project, monkeypatch):
    _inspect_says(monkeypatch, json.dumps({"tris": 150_000}))
    tool = Hullyeah()
    tool.configure({"max_input_tris": 100_000})

    assert "up to 100,000" in tool.run("", project).stderr


def test_a_mesh_under_the_cap_runs(project, monkeypatch):
    calls = _inspect_says(monkeypatch, json.dumps({"tris": 199_000}))

    result = Hullyeah().run("", project)

    assert result.exit_code == 0
    assert [c[0] for c in calls] == ["inspect", "eval"]


def test_unreadable_mesh_is_refused(project, monkeypatch):
    _inspect_says(monkeypatch, "", exit_code=1)
    assert "could not read assets/models/raw/troll.glb" in Hullyeah().run("", project).stderr


def test_names_and_counts():
    assert asset_name("Troll King-2") == "Troll_King_2"
    assert asset_name("3crate") == "m_3crate"
    assert triangle_count('{"ok":true,"tris":5000}') == 5000
    assert triangle_count("not json") is None


def _glb(nodes):
    text = json.dumps({"nodes": [{"name": n} for n in nodes],
                       "scenes": [{"nodes": list(range(len(nodes)))}]}).encode()
    text += b" " * (-len(text) % 4)
    binary = b"\0" * 8
    body = struct.pack("<I4s", len(text), b"JSON") + text + struct.pack("<I4s", len(binary), b"BIN\0") + binary
    return b"glTF" + struct.pack("<II", 2, 12 + len(body)) + body


def _read(path):
    data = path.read_bytes()
    length = struct.unpack("<I", data[12:16])[0]
    assert struct.unpack("<I", data[8:12])[0] == len(data)
    return json.loads(data[20:20 + length]), data[20 + length:]


def test_keep_only_hulls_drops_the_model_from_the_scene(tmp_path):
    path = tmp_path / "c.glb"
    path.write_bytes(_glb(["crate", "UCX_crate_01", "UCX_crate_02"]))

    keep_only_hulls(path, "crate")

    gltf, rest = _read(path)
    assert gltf["scenes"][0]["nodes"] == [1, 2]
    assert rest.endswith(b"BIN\0" + b"\0" * 8)


def test_keep_only_hulls_refuses_a_file_without_hulls(tmp_path):
    path = tmp_path / "c.glb"
    path.write_bytes(_glb(["crate"]))
    with pytest.raises(ValueError, match="no hulls"):
        keep_only_hulls(path, "crate")


def test_a_source_named_ucx_is_not_kept_as_a_hull(tmp_path):
    path = tmp_path / "c.glb"
    path.write_bytes(_glb(["UCX_crate", "UCX_UCX_crate_01"]))

    keep_only_hulls(path, "UCX_crate")

    assert _read(path)[0]["scenes"][0]["nodes"] == [1]


def _fake_runs(monkeypatch, exports):
    """Every inspect says 1000 tris; each eval writes `exports` (hull node
    names, or None for a failed export) in order."""
    queue = list(exports)

    def fake(name, executable, args, workdir, timeout_s, *a, **k):
        now = hy.datetime.now(hy.timezone.utc)
        if args[0] == "inspect":
            return make_result(name, now, 0, '{"tris": 1000}', "")
        nodes = queue.pop(0)
        if nodes is None:
            return make_result(name, now, 1, "", "export failed")
        (workdir / args[args.index("--glb") + 1]).write_bytes(_glb(nodes))
        return make_result(name, now, 0, "", "")

    monkeypatch.setattr(hy, "run_command", fake)
    monkeypatch.setattr("app.tools.base.run_command", fake)


def test_collision_files_are_saved_only_when_every_export_worked(project, monkeypatch):
    (project / "assets" / "models" / "crate_collision.glb").unlink()
    (project / "assets" / "models" / "barrel.glb").write_bytes(b"x")
    _fake_runs(monkeypatch, [["barrel", "UCX_barrel_01"], None])

    result = Hullyeah().run("mode=collision", project)

    assert result.exit_code == 1
    models = project / "assets" / "models"
    assert sorted(p.name for p in models.iterdir() if p.is_file()) == ["barrel.glb", "crate.glb"]


def test_a_saved_collision_file_holds_only_the_hulls(project, monkeypatch):
    _fake_runs(monkeypatch, [["crate", "UCX_crate_01"]])

    result = Hullyeah().run("mode=collision\nfile=assets/models/crate.glb", project)

    assert result.exit_code == 0, result.stderr
    gltf, _ = _read(project / "assets" / "models" / "crate_collision.glb")
    assert gltf["scenes"][0]["nodes"] == [1]
    assert not list(project.glob(".hullyeah-run-*"))


def test_a_hull_less_export_saves_no_collision_file_at_all(project, monkeypatch):
    (project / "assets" / "models" / "crate_collision.glb").unlink()
    (project / "assets" / "models" / "barrel.glb").write_bytes(b"x")
    _fake_runs(monkeypatch, [["barrel", "UCX_barrel_01"], ["crate"]])

    result = Hullyeah().run("mode=collision", project)

    assert result.exit_code == 1 and "No collision file was saved" in result.stderr
    assert not (project / "assets" / "models" / "barrel_collision.glb").exists()
    assert not list(project.glob(".hullyeah-run-*"))


def test_someone_elses_staging_file_is_left_alone(project, monkeypatch):
    other = project / ".hullyeah-run-other"
    other.mkdir()
    (other / "crate_collision.glb").write_bytes(b"theirs")
    _fake_runs(monkeypatch, [["crate", "UCX_crate_01"]])

    assert Hullyeah().run("mode=collision\nfile=assets/models/crate.glb", project).exit_code == 0
    assert (other / "crate_collision.glb").read_bytes() == b"theirs"


# ---- the real program (skipped when it isn't installed)

def _real_hullyeah(project):
    tool = load_tools(ROOT / "config" / "capabilities.yaml")["hullyeah"]
    if not tool.available():
        pytest.skip("Hullyeah is not installed (see config/capabilities.yaml)")
    raw = project / "assets" / "models" / "raw"
    for old in (raw / "troll.glb", project / "assets" / "models" / "crate.glb",
                project / "assets" / "models" / "crate_collision.glb"):
        old.unlink()
    made = hy.run_command("hullyeah", tool.executable,
                          ["eval", "-q", "-e", 'rock = scan_fixture("rock", subdiv=4)',
                           "--glb", "assets/models/raw/rock.glb"], project, 120)
    assert made.exit_code == 0, made.stderr
    return tool


def test_real_full_mode_makes_lods_hulls_and_a_texture(project):
    tool = _real_hullyeah(project)

    result = tool.run("tris=800\ntex=256\nvoxels=64\nhulls=8", project)

    assert result.exit_code == 0, result.stderr
    gltf, _ = _read(project / "assets" / "models" / "rock.glb")
    names = [n.get("name") for n in gltf["nodes"]]
    assert {"rock", "rock_LOD1", "rock_LOD2"} <= set(names)
    assert any(n.startswith("UCX_rock_") for n in names)
    assert gltf.get("images")
    assert (project / "assets" / "previews" / "rock.png").stat().st_size > 0


def test_real_collision_mode_keeps_only_hulls(project):
    tool = _real_hullyeah(project)
    (project / "assets" / "models" / "raw" / "rock.glb").replace(project / "assets" / "models" / "rock.glb")

    result = tool.run("mode=collision\nhulls=8", project)

    assert result.exit_code == 0, result.stderr
    gltf, _ = _read(project / "assets" / "models" / "rock_collision.glb")
    roots = [gltf["nodes"][i]["name"] for i in gltf["scenes"][0]["nodes"]]
    assert roots and all(name.startswith("UCX_rock_") for name in roots)
