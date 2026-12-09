"""v0.4 W3: the Play button and the game convention."""
from app.packer import build_brief
from app.play import play_file
from conftest import link


def make_game(client, settings):
    client.post("/projects", data={"name": "MyGame", "type": "game"})
    folder = settings.projects_root / "MyGame"
    (folder / "index.html").write_text("<script src='src/main.js'></script>", encoding="utf-8")
    (folder / "src" / "main.js").write_text("draw();", encoding="utf-8")
    (folder / "runs" / "1-brief.md").write_text("secret brief", encoding="utf-8")
    return folder


def test_play_serves_the_index_and_its_files(client, settings):
    make_game(client, settings)
    page = client.get("/projects/1/play/")
    assert page.status_code == 200
    assert "src/main.js" in page.text
    assert page.headers["cache-control"] == "no-store"
    script = client.get("/projects/1/play/src/main.js")
    assert script.text == "draw();"
    assert script.headers["content-type"].startswith("text/javascript")


def test_play_refuses_parent_folders_git_and_runs(client, settings):
    make_game(client, settings)
    (settings.projects_root / "outside.txt").write_text("no", encoding="utf-8")
    for rel in ("..%2Foutside.txt", ".git/config", ".GIT/config", "runs/1-brief.md",
                "RUNS/1-brief.md", "missing.js"):
        assert client.get(f"/projects/1/play/{rel}").status_code == 404, rel


def test_play_file_refuses_paths_leaving_the_folder(tmp_path):
    folder = tmp_path / "game"
    (folder / "src").mkdir(parents=True)
    (folder / "index.html").write_text("hi", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("no", encoding="utf-8")
    assert play_file(folder, "") == (folder / "index.html").resolve()
    for rel in ("../outside.txt", "src/../../outside.txt", r"src\..\..\outside.txt", "runs"):
        assert play_file(folder, rel) is None, rel


def test_play_button_shows_only_with_an_index(client, settings):
    client.post("/projects", data={"name": "Tool", "type": "utility"})
    assert f"{link(1)}/play/" not in client.get("/projects/1").text and "/play/" not in client.get("/projects/1").text
    folder = make_game(client, settings)
    assert f'href="{link(2)}/play/"' in client.get("/projects/2").text
    (folder / "index.html").unlink()
    assert "Play</summary>" not in client.get("/projects/2").text


def test_a_new_game_project_s_briefs_carry_the_double_click_rule(client, settings):
    folder = make_game(client, settings)
    text = build_brief("Add a barn", "", folder, []).text
    assert "If this is a plain HTML/JS web game (no engine)" in text
    assert "opened by double-click" in text
    assert "no fetch() of local files" in text
    assert "Games made with an engine (Godot" in text
