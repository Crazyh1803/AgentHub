"""The standing Sketchbook project (Dan, 2026-12-02)."""

import json
from contextlib import closing
from datetime import datetime, timezone

import pytest

from app import main, sketchbook
from app import engine
from app import core
from app.adapters.base import RunResult
from app.db import connect
from app.projects import ensure_standing, load_types
from app.tools.base import ParamError, Tool, parse_params
from conftest import link, uid
from fastapi.testclient import TestClient

TYPES = load_types(core.TYPES_DIR)


class FakeComfy(Tool):
    """Stands in for ComfyUI: saves a tiny 'image' and its sidecar the way
    the real tool does."""

    name = "comfyui"
    executable = "ComfyUI"
    seen: list[dict] = []

    def command_line(self, text, workdir):
        return "ComfyUI " + " ".join(sorted(parse_params(text)))

    def run(self, text, workdir):
        params = parse_params(text)
        type(self).seen.append(params)
        out = workdir / params["out"]
        out.mkdir(parents=True, exist_ok=True)
        seed = 100 + len(type(self).seen)
        (out / f"pic_{seed}.png").write_bytes(b"png")
        (out / f"pic_{seed}.json").write_text(json.dumps({
            "workflow": params.get("workflow", "z-image-turbo"), "prompt": params["prompt"],
            "seed": seed, "images": [f"{params['out']}/pic_{seed}.png"]}), encoding="utf-8")
        now = datetime.now(timezone.utc)
        return RunResult(agent=self.name, started_at=now, finished_at=now, duration_s=0.1,
                         exit_code=0, stdout="Saved", stderr="")


@pytest.fixture
def book(client, settings, monkeypatch, tmp_path):
    """The standing projects (Ideas 1, Sketchbook 2), a Game project (3) and a fake ComfyUI."""
    caps = tmp_path / "capabilities.yaml"
    caps.write_text("comfyui:\n  can_drive: [hub]\n  run_timeout_minutes: 2\n", encoding="utf-8")
    monkeypatch.setattr(core, "CAPABILITIES_FILE", caps)
    monkeypatch.setattr(core, "tools", {"comfyui": FakeComfy()})
    monkeypatch.setattr(core, "tool_health", {"comfyui": True})
    FakeComfy.seen = []
    with closing(connect(settings.db_path)) as conn:
        assert ensure_standing(conn, settings.projects_root, TYPES) == []
        book_id = conn.execute("SELECT id FROM projects WHERE type = 'sketchbook'").fetchone()["id"]
    client.post("/projects", data={"name": "Farm", "type": "game"})
    return book_id


def test_drawing_runs_comfyui_into_sketches_and_fills_the_gallery(client, settings, book):
    response = client.post(f"/projects/{book}/sketches", data={"prompt": "a red\nfox", "count": "2"})
    assert response.headers["HX-Redirect"].startswith("/runs/")
    assert FakeComfy.seen[-1] == {"prompt": "a red fox", "out": "sketches", "count": "2"}

    page = client.get(f"/projects/{book}").text
    assert "New sketch" in page and "Make a plan" not in page
    assert f'src="{link(book)}/play/sketches/pic_101.png"' in page
    assert ">Farm</option>" in page                         # a Send to project choice
    assert ">Ideas</option>" not in page                    # never another standing project
    assert client.get(f"/projects/{book}/play/sketches/pic_101.png").content == b"png"


def test_again_keeps_the_prompt_and_workflow(client, book):
    client.post(f"/projects/{book}/sketches", data={"prompt": "a fox", "count": "1"})
    client.post(f"/projects/{book}/sketches/again", data={"image": "sketches/pic_101.png"})
    assert FakeComfy.seen[-1] == {"prompt": "a fox", "out": "sketches", "count": "1",
                                  "workflow": "z-image-turbo"}
    assert client.post(f"/projects/{book}/sketches/again",
                       data={"image": "../project.yaml"}).status_code == 404


def test_send_to_project_copies_into_generated_never_final(client, settings, book):
    client.post(f"/projects/{book}/sketches", data={"prompt": "a fox", "count": "1"})
    for _ in range(2):
        answer = client.post(f"/projects/{book}/sketches/send",
                             data={"image": "sketches/pic_101.png", "target": uid(3)}).text
    folder = settings.projects_root / "Farm" / "assets" / "generated" / "sketchbook"
    assert sorted(p.name for p in folder.iterdir()) == ["pic_101.json", "pic_101.png",
                                                        "pic_101_2.json", "pic_101_2.png"]
    assert "assets/generated/sketchbook/pic_101_2.png" in answer
    copied_to = answer.split('href="')[1].split('"')[0]
    assert copied_to == link(3) and TestClient(main.app).get(copied_to).status_code == 200
    assert "assets/generated/sketchbook/pic_101.png" in client.get("/projects/3/assets/folder?path=assets/generated/sketchbook").text   # indexed
    refused = client.post(f"/projects/{book}/sketches/send",
                          data={"image": "sketches/pic_101.png", "target": uid(book)}).text
    assert "Pick a project" in refused
    refused = client.post(f"/projects/{book}/sketches/send",
                          data={"image": "sketches/pic_101.png", "target": "3"}).text      # an id, not a uid
    assert "Pick a project" in refused


def test_rewrite_with_qwen_fills_the_prompt_and_draws_nothing(client, book, monkeypatch):
    client.post(f"/projects/{book}/sketches", data={"prompt": "a fox in a field", "count": "1"})
    asked = []

    def fake_qwen(brief, folder):
        asked.append(brief)
        now = datetime.now(timezone.utc)
        return RunResult(agent="ollama", started_at=now, finished_at=now, duration_s=0.1,
                         exit_code=0, stdout="```\nprompt=a fox in a field at night, moonlight\n```", stderr="")

    monkeypatch.setattr(engine, "_ask_qwen", fake_qwen)
    monkeypatch.setattr(engine, "_qwen_up", lambda: True)
    form = client.post(f"/projects/{book}/sketches/rewrite", data={
        "prompt": "make it night", "count": "1", "based_on": "sketches/pic_101.png"}).text
    assert "a fox in a field at night, moonlight</textarea>" in form
    assert "prompt=a fox in a field" in asked[0] and "make it night" in asked[0]
    assert len(FakeComfy.seen) == 1


def test_sketch_errors_come_back_in_the_form(client, book, monkeypatch):
    assert "Write what the image should show" in client.post(
        f"/projects/{book}/sketches", data={"prompt": "  ", "count": "1"}).text
    monkeypatch.setattr(core, "tool_health", {"comfyui": False})
    assert "isn't running right now" in client.post(
        f"/projects/{book}/sketches", data={"prompt": "a fox", "count": "1"}).text


def test_params_and_prompt_parsing():
    assert sketchbook.params("a  fox\n", 3) == "prompt=a fox\nout=sketches\ncount=3"
    with pytest.raises(ParamError):
        sketchbook.params("a fox", 5)
    assert sketchbook.prompt_of("Sure!\n`prompt=a cat`") == "a cat"
    assert sketchbook.prompt_of("no params") == ""
    assert sketchbook.title("x" * 80).endswith("...")


def test_a_sketch_s_run_page_shows_the_picture_and_draws_it_again_on_a_reply(client, settings, book, monkeypatch):
    monkeypatch.setattr(engine, "picture_helpers", list)
    monkeypatch.setattr(engine, "_qwen_up", lambda: False)
    response = client.post(f"/projects/{book}/sketches", data={"prompt": "a red fox", "count": "1"})
    run_page = response.headers["HX-Redirect"]
    page = client.get(run_page).text
    assert f'<img src="{link(book)}/play/sketches/pic_101.png"' in page
    assert f'href="{link(book)}#sketches">Open in Sketchbook</a>' in page
    assert "What is wrong with it?" in page                   # PM3: he can say so, in plain words
    run_id = int(run_page.rsplit("/", 1)[1])
    refused = client.post(f"/runs/{run_id}/reply", data={"project": link(book).rsplit("/", 1)[1],
                                                         "message": "make it blue"})
    assert "nothing can read your words" in refused.text      # no agent that looks, no Qwen
    with closing(connect(settings.db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
    again = client.post(f"/runs/{run_id}/reply", data={"project": link(book).rsplit("/", 1)[1],
                                                       "message": "prompt=a blue fox"})
    assert "a blue fox" in client.get(again.headers["HX-Redirect"]).text


def test_delete_removes_the_picture_and_its_sidecar_and_the_gallery_forgets_it(client, settings, book):
    client.post(f"/projects/{book}/sketches", data={"prompt": "a red fox", "count": "1"})
    folder = next(p for p in settings.projects_root.iterdir() if (p / "sketches" / "pic_101.png").is_file())
    page = client.get(f"/projects/{book}").text
    assert 'hx-post="' + link(book) + '/sketches/delete"' in page and "Delete this picture for good?" in page
    answer = client.post(f"/projects/{book}/sketches/delete", data={"image": "sketches/pic_101.png"})
    assert answer.headers["HX-Refresh"] == "true"
    assert not (folder / "sketches" / "pic_101.png").exists() and not (folder / "sketches" / "pic_101.json").exists()
    assert "pic_101" not in client.get(f"/projects/{book}").text
    with closing(connect(settings.db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM assets WHERE path LIKE '%pic_101%'").fetchone()[0] == 0


def test_delete_keeps_a_shared_sidecar_for_the_other_image(tmp_path):
    (tmp_path / "sketches").mkdir()
    for name in ("a.png", "b.png"):
        (tmp_path / "sketches" / name).write_bytes(b"png")
    sidecar = tmp_path / "sketches" / "two.json"
    sidecar.write_text(json.dumps({"prompt": "x", "images": ["sketches/a.png", "sketches/b.png"]}), encoding="utf-8")
    sketch = sketchbook.find(tmp_path, "sketches/a.png")
    assert sketchbook.delete(tmp_path, sketch) == ["sketches/a.png"]
    assert json.loads(sidecar.read_text(encoding="utf-8"))["images"] == ["sketches/b.png"]
    assert [s["image"] for s in sketchbook.gallery(tmp_path)] == ["sketches/b.png"]


def test_delete_refuses_anything_that_is_not_a_sketch(client, settings, book):
    for image in ("../STATE.md", "sketches/nope.png", "STATE.md"):
        assert client.post(f"/projects/{book}/sketches/delete", data={"image": image}).status_code == 404



def test_a_sidecar_pointing_outside_sketches_is_never_listed_or_deleted(tmp_path):
    (tmp_path / "sketches").mkdir()
    outside = tmp_path / "STATE.md"
    outside.write_text("keep me", encoding="utf-8")
    (tmp_path / "secret.png").write_bytes(b"png")
    sidecar = tmp_path / "sketches" / "evil.json"
    sidecar.write_text(json.dumps({"prompt": "x", "images": [
        "STATE.md", "secret.png", "sketches/../secret.png", str(tmp_path / "secret.png")]}), encoding="utf-8")
    assert sketchbook.gallery(tmp_path) == []
    assert sketchbook.find(tmp_path, "sketches/../secret.png") is None
    assert sketchbook.delete(tmp_path, {"image": "sketches/../secret.png", "sidecar": "sketches/evil.json"}) == []
    assert outside.is_file() and (tmp_path / "secret.png").is_file()


def _two(tmp_path, second="b.png"):
    (tmp_path / "sketches").mkdir(parents=True, exist_ok=True)
    for name in ("a.png", second):
        (tmp_path / "sketches" / name).write_bytes(b"x")
    sidecar = tmp_path / "sketches" / "two.json"
    sidecar.write_text(json.dumps({"prompt": "x", "images": ["sketches/a.png", f"sketches/{second}"]}),
                       encoding="utf-8")
    return sidecar


def test_a_video_beside_the_picture_keeps_the_sidecar(tmp_path):
    sidecar = _two(tmp_path, "clip.mp4")
    sketchbook.delete(tmp_path, sketchbook.find(tmp_path, "sketches/a.png"))
    assert json.loads(sidecar.read_text(encoding="utf-8"))["images"] == ["sketches/clip.mp4"]


def test_a_sidecar_that_cannot_be_rewritten_leaves_the_sketch_whole(tmp_path, monkeypatch):
    sidecar = _two(tmp_path)
    before = sidecar.read_text(encoding="utf-8")

    def refuse(*args):
        raise OSError("disk full")
    monkeypatch.setattr(sketchbook.os, "replace", refuse)
    with pytest.raises(OSError):
        sketchbook.delete(tmp_path, sketchbook.find(tmp_path, "sketches/a.png"))
    assert (tmp_path / "sketches" / "a.png").is_file() and sidecar.read_text(encoding="utf-8") == before
    assert [p.name for p in (tmp_path / "sketches").iterdir() if p.suffix == ".tmp"] == []


def test_a_linked_sketches_folder_or_picture_is_never_used(tmp_path):
    import _winapi
    elsewhere = tmp_path / "elsewhere"
    _two(elsewhere)
    project = tmp_path / "project"
    project.mkdir()
    try:
        _winapi.CreateJunction(str(elsewhere / "sketches"), str(project / "sketches"))
    except OSError as exc:
        pytest.skip(f"no junctions here: {exc}")
    assert sketchbook.gallery(project) == []
    assert sketchbook.delete(project, {"image": "sketches/a.png", "sidecar": "sketches/two.json"}) == []
    assert (elsewhere / "sketches" / "a.png").is_file()
