import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import install
from app import inventory as inv
from app import toolfinder as tf

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)


def days_ago(n):
    return (NOW - timedelta(days=n)).isoformat()


def item(**changes):
    base = dict(key="comfy:a", kind="comfy", name="a", use_keys=["file:a.safetensors"])
    return inv.Item(**(base | changes))


def judged(*items, uses=None, installed=(), catalog=None):
    items = list(items)
    inv.judge(items, uses or {}, set(installed), catalog or {}, NOW, keep_days=30)
    return [(i.verdict, i.reason) for i in items]


# ---------- verdicts ----------

def test_something_that_depends_on_it_keeps_it():
    assert judged(item(depends=["workflow z-image"]))[0] == (inv.KEEP, "used by workflow z-image")


def test_recent_use_keeps_it_and_old_use_makes_it_unused():
    recent, old = judged(item(key="a"), item(key="b", use_keys=["file:b"]),
                         uses={"file:a.safetensors": days_ago(3), "file:b": days_ago(90)})
    assert recent[0] == inv.KEEP and old == (inv.UNUSED, f"last used {NOW - timedelta(days=90):%Y-%m-%d}")


def test_a_hub_install_is_kept_while_new_then_unused():
    new, old = judged(item(key="a", kind="hub", hub=True, installed_at=days_ago(2)),
                      item(key="b", kind="hub", hub=True, installed_at=days_ago(60)))
    assert new[0] == inv.KEEP
    assert old == (inv.UNUSED, "not used since it was installed")


def test_superseded_only_when_the_replacement_is_installed():
    catalog = {"video_generation": [tf.Option(id="new", what="", free=True, replaces=["old"])]}
    old = item(kind="hub", hub=True, catalog_id="old", installed_at=days_ago(60))
    assert judged(old, installed={"new"}, catalog=catalog)[0][0] == inv.SUPERSEDED
    assert judged(old, installed=set(), catalog=catalog)[0][0] == inv.UNUSED


def test_unexplained_files_are_orphans_and_outside_installs_unknown():
    orphan, explained, folder, ollama = judged(
        item(key="a"), item(key="b", explained=True), item(key="c", kind="folder", use_keys=[]),
        item(key="d", kind="ollama", use_keys=["ollama:x"]))
    assert orphan[0] == inv.ORPHAN and "ComfyUI's own window" in orphan[1]
    assert explained[0] == inv.UNKNOWN and folder[0] == inv.ORPHAN and ollama[0] == inv.UNKNOWN


def test_freeable_counts_each_path_once_and_only_on_that_disk(tmp_path, monkeypatch):
    tools, other = tmp_path / "tools", tmp_path / "other"
    folder = tools / "venv"
    items = [item(key="a", paths=[str(other / "a.bin")], sizes=[2]),
             item(key="b", paths=[str(other / "b.bin")], sizes=[5], depends=["x"]),      # kept
             item(key="c", kind="folder", paths=[str(folder)], sizes=[3], use_keys=[]),
             item(key="d", kind="hub", hub=True, installed_at=days_ago(90),
                  paths=[str(folder / "inner.bin"), str(tools / "own.bin")], sizes=[1, 4])]
    for i in items:
        i.size_bytes = sum(i.sizes) * inv.GB
        i.sizes = [n * inv.GB for n in i.sizes]
    inv.judge(items, {}, set(), {}, NOW, 30)
    assert inv.freeable_gb(items) == 2 + 3 + 4                  # inner.bin is inside venv: once
    monkeypatch.setattr(inv, "_device", lambda path: 1 if "tools" in str(path) else 2)
    assert inv.freeable_gb(items, on=tools) == 3 + 4             # a.bin is on another disk
    assert inv.freeable_gb(items, on=other) == 2


# ---------- scan ----------

def test_scan_finds_hub_installs_models_folders_and_recipes(tmp_path):
    models, tools = tmp_path / "models", tmp_path / "tools"
    (models / "vae").mkdir(parents=True)
    hub_file = models / "vae" / "hub.safetensors"
    hub_file.write_bytes(b"h" * 10)
    (models / "vae" / "mine.safetensors").write_bytes(b"m" * 20)
    (models / "vae" / ".mine.safetensors.x.partial").write_bytes(b"p")
    (models / "vae" / "notes.txt").write_text("x")
    tools.mkdir()
    (tools / "old-thing").mkdir()
    (tools / "old-thing" / "a.bin").write_bytes(b"o" * 5)
    log = tools / "installs.jsonl"
    log.write_text(json.dumps({"time": days_ago(1), "action": "install", "id": "vid",
                               "project": "C:/p", "files": [{"file": str(hub_file), "sha256": "ab"}]}) + "\n",
                   encoding="utf-8")
    venv = tmp_path / "venv"
    (venv / "Scripts").mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text("x")
    (venv / "Scripts" / "python.exe").write_bytes(b"p" * 7)
    flows = tmp_path / "flows"
    flows.mkdir()
    (flows / "make.json").write_text('{"1": {"inputs": {"vae_name": "Mine.safetensors"}}}')
    src = inv.Sources(log=log, comfy_models=models, tools_root=tools,
                      tool_sources={"model3d": '"vae_name": "hub.safetensors"'},
                      recipes={"dan_voice": str(venv / "Scripts" / "python.exe"), "git": "git"},
                      ollama_list=lambda: [("qwen", 9 * inv.GB)], workflow_dirs=[flows],
                      type_tools={"social": ["git", "dan_voice"]}, ollama_default="qwen")
    found = {i.key: i for i in inv.scan(src)}
    assert set(found) == {"hub:vid", "comfy:vae/mine.safetensors", "ollama:qwen",
                          f"recipe:{venv}", "folder:old-thing"}
    assert found["hub:vid"].hub and found["hub:vid"].size_bytes == 10 and found["hub:vid"].project == "C:/p"
    assert found["comfy:vae/mine.safetensors"].depends == ["workflow make"]
    assert found["hub:vid"].depends == ["tool model3d"]
    assert found["hub:vid"].token == install.confirm_token(log, "vid")
    assert found[f"recipe:{venv}"].depends == ["recipe dan_voice", "project type social"]
    assert found[f"recipe:{venv}"].size_bytes == 8
    assert found["ollama:qwen"].depends and found["folder:old-thing"].size_bytes == 5


def test_an_uninstalled_or_missing_hub_file_is_not_listed(tmp_path):
    gone = tmp_path / "gone.safetensors"
    log = tmp_path / "installs.jsonl"
    log.write_text(json.dumps({"action": "install", "id": "vid", "files": [{"file": str(gone)}]}),
                   encoding="utf-8")
    assert inv.scan(inv.Sources(log=log)) == []


def test_ollama_list_is_parsed():
    text = ("NAME                     ID              SIZE      MODIFIED\n"
            "qwen2.5-coder:14b-16k    abc123          9.0 GB    2 weeks ago\n"
            "ak-qwen:latest           def456          274 MB    3 days ago\n")
    assert inv.parse_ollama_list(text) == [("qwen2.5-coder:14b-16k", 9_000_000_000),
                                           ("ak-qwen:latest", 274_000_000)]


# ---------- usage ----------

def test_usage_reads_runs_tool_calls_and_sidecars(tmp_path):
    db = tmp_path / "hub.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE runs (agent TEXT, model TEXT, started_at TEXT, finished_at TEXT)")
        conn.executemany("INSERT INTO runs VALUES (?, ?, ?, ?)", [
            ("dan_voice", None, "2026-12-01T10:00:00+00:00", "2026-12-01T10:05:00+00:00"),
            ("ollama", None, "2026-11-01T10:00:00", None)])
    project = tmp_path / "p"
    (project / "runs").mkdir(parents=True)
    (project / "runs" / "tool-calls.md").write_text(
        "# Tool calls\n\n## 2026-12-02 07:12:24 UTC: openscad, exit code 0\n", encoding="utf-8")
    (project / "assets").mkdir()
    (project / "assets" / "cat_1.json").write_text(json.dumps(
        {"workflow": "z", "prompt_id": "1", "model": ["sub\\Z-Image.safetensors"]}), encoding="utf-8")
    (project / "node_modules").mkdir()
    (project / "node_modules" / "x.json").write_text(json.dumps({"workflow": 1, "model": "skip.bin"}))
    uses = inv.usage(db, [project], ollama_default="qwen")
    assert uses["tool:dan_voice"].startswith("2026-12-01T10:05")
    assert uses["ollama:qwen"].startswith("2026-11-01T10:00")
    assert uses["tool:openscad"].startswith("2026-12-02T07:12:24")
    assert "file:z-image.safetensors" in uses and "file:skip.bin" not in uses


# ---------- settings and cache ----------

def test_cache_round_trip_and_staleness(tmp_path):
    path = tmp_path / "inventory.json"
    assert inv.load(path) == ("", [])
    inv.save(path, [item(size_bytes=3)], NOW)
    when, items = inv.load(path)
    assert items[0].size_bytes == 3 and not inv.stale(when, NOW + timedelta(hours=23), 24)
    assert inv.stale(when, NOW + timedelta(hours=25), 24) and inv.stale("", NOW, 24)


def test_settings_have_safe_defaults(tmp_path):
    path = tmp_path / "settings.yaml"
    path.write_text("inventory: {keep_days: 0, scan_hours: 6}\n", encoding="utf-8")
    loaded = inv.load_settings(path)
    assert (loaded.keep_days, loaded.scan_hours) == (30, 6)
    assert inv.load_settings(tmp_path / "missing.yaml") == inv.Settings()


def test_the_catalog_reads_replaces(tmp_path):
    path = tmp_path / "catalog.yaml"
    path.write_text("video:\n  free:\n    - {id: b, what: x, replaces: [a]}\n", encoding="utf-8")
    assert tf.load_catalog(path)["video"][0].replaces == ["a"]


def test_workflows_with_the_same_name_in_two_folders_are_both_read(tmp_path):
    models = tmp_path / "models"
    models.mkdir()
    (models / "a.safetensors").write_bytes(b"a")
    (models / "b.safetensors").write_bytes(b"b")
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir(), two.mkdir()
    (one / "make.json").write_text('{"x": "a.safetensors"}')
    (two / "make.json").write_text('{"x": "b.safetensors"}')
    found = {i.name: i for i in inv.scan(inv.Sources(comfy_models=models, workflow_dirs=[one, two]))}
    assert found["a.safetensors"].depends == ["workflow make"] == found["b.safetensors"].depends


def test_hub_installs_are_found_with_the_journal_in_comfyuis_folder(tmp_path):
    models = tmp_path / "models"
    (models / "vae").mkdir(parents=True)
    model = models / "vae" / "m.safetensors"
    model.write_bytes(b"m")
    log = tf.install_log(tf.Settings(comfyui_models=models))
    log.write_text(json.dumps({"action": "install", "id": "vid", "files": [{"file": str(model), "sha256": "ab"}]}),
                   encoding="utf-8")
    found = inv.scan(inv.Sources(log=log, comfy_models=models))
    assert [i.key for i in found] == ["hub:vid"]


def test_a_cache_an_older_hub_wrote_counts_as_never_scanned(tmp_path):
    path = tmp_path / "inventory.json"
    old = {"scanned_at": NOW.isoformat(), "items": [{"key": "a", "kind": "comfy", "name": "a", "paths": ["x"]}]}
    path.write_text(json.dumps(old), encoding="utf-8")
    assert inv.load(path) == ("", []) and inv.stale("", NOW, 24)
