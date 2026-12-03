import hashlib
import io
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from app import install, toolfinder as tf
from app.tools.base import ParamError
from app.tools.installer import Installer

DATA = b"model bytes" * 1000
SHA = hashlib.sha256(DATA).hexdigest()


def catalog_text(sha=SHA, url="https://x/model.bin", to="diffusion_models/m.safetensors", method="comfy_models"):
    return f"""
video_generation:
  free:
    - id: vid
      what: a video model
      method: {method}
      files: [{{url: "{url}", to: "{to}", size_gb: 1, sha256: "{sha}"}}]
      licence: MIT
      becomes: comfyui workflow=vid
  paid:
    - {{id: cloud, what: a cloud model, cost: per second}}
"""


@pytest.fixture
def setup(tmp_path, monkeypatch):
    """A catalog, settings and a project folder; downloads come from memory."""
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    settings = tmp_path / "settings.yaml"
    settings.write_text(f"tool_install:\n  comfyui_models: {(tmp_path / 'models').as_posix()}\n"
                        f"  tools_root: {(tmp_path / 'tools').as_posix()}\n  min_free_gb: 30\n", encoding="utf-8")
    monkeypatch.setattr(tf, "_free_gb", lambda folder: 500.0)
    calls = []

    def opener(request, timeout):
        calls.append(request.full_url)
        return io.BytesIO(DATA)

    def run(text=catalog_text(), *extra, open_with=opener):
        catalog = tmp_path / "catalog.yaml"
        catalog.write_text(text, encoding="utf-8")
        return install.main(["--catalog", str(catalog), "--settings", str(settings), *extra], opener=open_with)

    run.calls, run.models, run.tools, run.project = calls, tmp_path / "models", tmp_path / "tools", project
    return run


def test_install_downloads_checks_the_hash_and_records_it(setup, capsys):
    assert setup(catalog_text(), "--id", "vid") == 0
    dest = setup.models / "diffusion_models" / "m.safetensors"
    assert dest.read_bytes() == DATA
    assert not dest.with_name("m.safetensors.partial").exists()
    assert setup.calls == ["https://x/model.bin"]
    assert f"sha256 {SHA}" in capsys.readouterr().out
    notes = (setup.project / "notes" / "installs.md").read_text(encoding="utf-8")
    assert "install vid (MIT), m.safetensors" in notes
    logged = json.loads((setup.tools / "installs.jsonl").read_text(encoding="utf-8"))
    assert (logged["action"], logged["id"], logged["new_gb"]) == ("install", "vid", 1)
    assert not (setup.tools / "install.lock").exists()

    assert setup(catalog_text(), "--id", "vid") == 0               # again: nothing downloaded
    assert len(setup.calls) == 1
    assert "HAVE" in capsys.readouterr().out


def test_a_hash_mismatch_deletes_the_file_and_fails(setup, capsys):
    assert setup(catalog_text(sha="0" * 64), "--id", "vid") == 4
    assert not list(setup.models.rglob("m.safetensors*"))
    assert "doesn't match the catalog" in capsys.readouterr().err
    assert not (setup.tools / "installs.jsonl").exists()


def test_an_entry_with_no_hash_prints_the_one_it_got(setup, capsys):
    assert setup(catalog_text(sha=""), "--id", "vid") == 0
    assert f"sha256 {SHA} (not in the catalog yet" in capsys.readouterr().out


@pytest.mark.parametrize("text, args, message", [
    (catalog_text(), ["--id", "nope"], "no option nope"),
    (catalog_text(), ["--id", "cloud"], "paid service"),
    (catalog_text(method="winget"), ["--id", "vid"], "doesn't do yet"),
    (catalog_text(url="http://x/model.bin"), ["--id", "vid"], "only https"),
    (catalog_text(to="../../evil.bin"), ["--id", "vid"], "is not a file inside"),
])
def test_bad_requests_are_refused_before_any_download(setup, capsys, text, args, message):
    assert setup(text, *args) == 2
    assert message in capsys.readouterr().err
    assert setup.calls == []


def test_an_install_that_would_eat_the_reserve_is_refused(setup, monkeypatch, capsys):
    monkeypatch.setattr(tf, "_free_gb", lambda folder: 30.5)
    assert setup(catalog_text(), "--id", "vid") == 3
    assert "under the 30 GB kept free" in capsys.readouterr().err


def test_a_failed_download_leaves_no_partial_file(setup, capsys):
    def broken(request, timeout):
        raise OSError("connection reset")
    assert setup(catalog_text(), "--id", "vid", open_with=broken) == 4
    assert not list(setup.models.rglob("*.partial"))


def test_one_install_at_a_time_but_a_dead_lock_is_cleared(setup, monkeypatch, capsys):
    setup.tools.mkdir()
    (setup.tools / "install.lock").write_text(str(os.getpid()), encoding="utf-8")
    assert setup(catalog_text(), "--id", "vid") == 3
    assert "another install is running" in capsys.readouterr().err
    monkeypatch.setattr(install, "pid_alive", lambda pid: False)
    assert setup(catalog_text(), "--id", "vid") == 0


def test_uninstall_deletes_only_the_catalog_files(setup):
    setup(catalog_text(), "--id", "vid")
    other = setup.models / "diffusion_models" / "keep.safetensors"
    other.write_bytes(b"x")
    assert setup(catalog_text(), "--id", "vid", "--uninstall") == 0
    assert not (setup.models / "diffusion_models" / "m.safetensors").exists()
    assert other.exists()
    assert "uninstall vid" in (setup.project / "notes" / "installs.md").read_text(encoding="utf-8")


def test_the_installer_tool_builds_its_command(tmp_path):
    tool = Installer()
    args = tool.command_args({"id": "wan21-t2v-1.3b"}, tmp_path)
    assert args[0].endswith("install.py") and args[1:] == ["--id", "wan21-t2v-1.3b"]
    assert tool.command_args({"id": "x", "action": "uninstall"}, tmp_path)[-1] == "--uninstall"
    for params in ({}, {"id": "a b"}, {"id": "x", "action": "zap"}, {"id": "x", "url": "https://evil"}):
        with pytest.raises(ParamError):
            tool.command_args(params, tmp_path)
    assert tool.hub_only and not tool.in_plans


# ---------- automatic-install rules ----------

def option(**changes):
    base = dict(id="vid", what="", free=True, method="comfy_models", licence="MIT", checked=True,
                files=[{"url": "https://x", "to": "a", "size_gb": 4, "sha256": "ab"}])
    return tf.Option(**(base | changes))


def test_an_option_passing_every_rule_has_no_reasons(tmp_path):
    rules = tf.AutoRules(enabled=True)
    assert tf.auto_reasons(option(), rules, tf.Settings(tools_root=tmp_path)) == []


def test_each_rule_gives_its_reason(tmp_path):
    reasons = tf.auto_reasons(
        option(checked=False, method="winget", licence="Stability AI Community License", not_ready="images only",
               files=[{"url": "https://x", "to": "a", "size_gb": 12}]),
        tf.AutoRules(), tf.Settings(tools_root=tmp_path))
    assert reasons == [
        "automatic installs are off (config/settings.yaml auto_install)",
        "its catalog entry isn't checked yet",
        "not every file has a sha256 in the catalog",
        "winget installs always need a click",
        "its licence (Stability AI Community License) isn't one of MIT, Apache-2.0",
        "the hub can't run it yet: images only",
        "12 GB, over the 10 GB limit",
    ]


def test_the_daily_limit_counts_installs_in_the_last_24_hours(tmp_path):
    now = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)
    log = tmp_path / "installs.jsonl"
    lines = [{"time": (now - timedelta(hours=2)).isoformat(), "action": "install", "id": "a", "new_gb": 9},
             {"time": (now - timedelta(hours=3)).isoformat(), "action": "install", "id": "b", "new_gb": 9},
             {"time": (now - timedelta(days=2)).isoformat(), "action": "install", "id": "c", "new_gb": 9},
             {"time": (now - timedelta(hours=1)).isoformat(), "action": "uninstall", "id": "a"}]
    log.write_text("\n".join(json.dumps(line) for line in lines) + "\nnot json\n", encoding="utf-8")
    assert tf.installed_gb_since(log, now - timedelta(days=1)) == 18
    big = option(files=[{"url": "https://x", "to": "a", "size_gb": 8, "sha256": "ab"}])
    assert tf.auto_reasons(option(), tf.AutoRules(enabled=True), tf.Settings(tools_root=tmp_path), now) == []
    reasons = tf.auto_reasons(big, tf.AutoRules(enabled=True), tf.Settings(tools_root=tmp_path), now)
    assert reasons == ["18 GB installed in the last 24 hours; this would pass the 25 GB a day"]


def test_auto_rules_load_with_safe_defaults(tmp_path):
    path = tmp_path / "settings.yaml"
    path.write_text("auto_install:\n  enabled: yes please\n  max_gb: -1\n  licences: [MIT]\n", encoding="utf-8")
    rules = tf.load_auto_rules(path)
    assert (rules.enabled, rules.max_gb, rules.licences) == (False, 10, ("MIT",))
    assert tf.load_auto_rules(tmp_path / "none.yaml") == tf.AutoRules()


def test_the_shipped_settings_keep_automatic_installs_off_until_g7():
    from app.settings import ROOT
    rules = tf.load_auto_rules(ROOT / "config" / "settings.yaml")
    assert rules.enabled is False and rules.licences == ("MIT", "Apache-2.0")
