"""v0.4 L6: what a run made, ready to show."""
from app.outputs import MAX_FILES, outputs


def write(folder, rel, data=b"x"):
    path = folder / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def test_each_file_type_gets_its_preview(tmp_path):
    for rel in ("assets/concepts/mug.png", "assets/models/mug.glb", "assets/previews/mug.png",
                "stl/bracket.stl", "stl/bracket.png", "assets/models/barn.glb",
                "assets/sprites/barn/barn_000.png", "assets/models/rock.blend",
                "assets/audio/hit.ogg", "out/walk.mp4", "out/idle.WEBM", "out/run.mov", "build/game.pck"):
        write(tmp_path, rel)
    write(tmp_path, "notes/items.md", "\n".join(f"line {i}" for i in range(30)).encode())
    changed = ["assets/concepts/mug.png", "assets/models/mug.glb", "stl/bracket.stl",
               "assets/models/barn.glb", "assets/models/rock.blend", "assets/audio/hit.ogg",
               "notes/items.md", "out/walk.mp4", "out/idle.WEBM", "out/run.mov", "build/game.pck", "src/gone.gd"]
    found = {o.path: o for o in outputs(tmp_path, changed).files}
    assert (found["assets/concepts/mug.png"].kind, found["assets/concepts/mug.png"].picture) == ("image", "assets/concepts/mug.png")
    assert found["assets/models/mug.glb"].picture == "assets/previews/mug.png"
    assert found["stl/bracket.stl"].picture == "stl/bracket.png"
    assert found["assets/models/barn.glb"].picture == "assets/sprites/barn/barn_000.png"
    assert (found["assets/models/rock.blend"].kind, found["assets/models/rock.blend"].picture) == ("model", None)
    assert found["assets/audio/hit.ogg"].kind == "sound"
    for rel in ("out/walk.mp4", "out/idle.WEBM", "out/run.mov"):
        assert (found[rel].kind, found[rel].picture, found[rel].can_pick) == ("video", None, True)
    assert not found["assets/audio/hit.ogg"].can_pick
    assert found["notes/items.md"].lines == [f"line {i}" for i in range(12)]
    assert found["build/game.pck"].kind == "other"
    assert found["src/gone.gd"].kind == "removed"


def test_run_records_and_godot_sidecars_are_left_out(tmp_path):
    write(tmp_path, "src/main.gd")
    found = outputs(tmp_path, ["runs/7.md", "RUNS/7-brief.md", ".git/config", "src/main.gd",
                               "src/main.gd.uid", "assets/a.png.import"])
    assert [o.path for o in found.files] == ["src/main.gd"]
    assert found.hidden == 2


def test_a_big_run_lists_the_first_files_and_counts_the_rest(tmp_path):
    changed = [f"src/f{i}.txt" for i in range(MAX_FILES + 5)]
    found = outputs(tmp_path, changed)
    assert len(found.files) == MAX_FILES and found.more == 5


def test_a_model_s_preview_shows_once(tmp_path):
    write(tmp_path, "assets/models/mug.glb")
    write(tmp_path, "assets/previews/mug.png")
    found = outputs(tmp_path, ["assets/models/mug.glb", "assets/previews/mug.png"])
    assert [(o.path, o.picture) for o in found.files] == [("assets/models/mug.glb", "assets/previews/mug.png")]


def test_pictures_and_sounds_come_before_text(tmp_path):
    for rel in ("a/sheet.json", "a/sheet.png", "a/hit.wav"):
        write(tmp_path, rel)
    found = outputs(tmp_path, ["a/sheet.json", "a/sheet.png", "a/hit.wav", "a/gone.txt"])
    assert [o.kind for o in found.files] == ["image", "sound", "text", "removed"]
