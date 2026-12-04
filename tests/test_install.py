import hashlib
import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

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
      files: [{{url: "{url}", to: "{to}", size_gb: 0.00001, sha256: "{sha}"}}]
      licence: MIT
      becomes: comfyui workflow=vid
  paid:
    - {{id: cloud, what: a cloud model, cost: per second}}
"""


def entries(setup):
    lines = (setup.tools / "installs.jsonl").read_text(encoding="utf-8").splitlines()
    logged = [json.loads(line) for line in lines]
    return [e for e in logged if e["action"] not in ("temp", "temp_done")]


@pytest.fixture
def setup(tmp_path, monkeypatch):
    """A catalog, settings and a project folder; downloads come from memory."""
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.chdir(project)
    settings = tmp_path / "settings.yaml"
    settings.write_text(f"tool_install:\n  comfyui_models: {(tmp_path / 'models').as_posix()}\n"
                        f"  tools_root: {(tmp_path / 'tools').as_posix()}\n  min_free_gb: 30\n", encoding="utf-8")
    monkeypatch.setattr(install, "_free_gb", lambda folder: 500.0)
    monkeypatch.setattr(install, "sleep", lambda seconds: sleeps.append(seconds))
    sleeps = []
    calls = []

    def opener(request, timeout):
        calls.append(request.full_url)
        return io.BytesIO(DATA)

    def run(text=catalog_text(), *extra, open_with=opener):
        catalog = tmp_path / "catalog.yaml"
        catalog.write_text(text, encoding="utf-8")
        return install.main(["--catalog", str(catalog), "--settings", str(settings), *extra], opener=open_with)

    run.calls, run.models, run.tools, run.project = calls, tmp_path / "models", tmp_path / "tools", project
    run.sleeps = sleeps
    return run


def test_install_downloads_checks_the_hash_and_records_it(setup, capsys):
    assert setup(catalog_text(), "--id", "vid") == 0
    dest = setup.models / "diffusion_models" / "m.safetensors"
    assert dest.read_bytes() == DATA
    assert not list(dest.parent.glob("*.partial"))
    assert setup.calls == ["https://x/model.bin"]
    assert f"sha256 {SHA}" in capsys.readouterr().out
    notes = (setup.project / "notes" / "installs.md").read_text(encoding="utf-8")
    assert "install vid (MIT), m.safetensors" in notes
    logged = entries(setup)
    assert [e["action"] for e in logged] == ["pending", "install"]
    item = logged[-1]["files"][0]
    assert item["bytes"] == len(DATA) and item["sha256"] == SHA
    assert (item["dev"], item["ino"]) == (dest.stat().st_dev, dest.stat().st_ino)
    assert item["mark"] and install.read_mark(dest) == item["mark"]

    assert setup(catalog_text(), "--id", "vid") == 0               # again: nothing downloaded
    assert len(setup.calls) == 1
    assert "HAVE" in capsys.readouterr().out


def test_a_hash_mismatch_deletes_the_file_and_fails(setup, capsys):
    assert setup(catalog_text(sha="0" * 64), "--id", "vid") == 4
    assert not list(setup.models.rglob("*m.safetensors*"))
    assert "doesn't match the catalog" in capsys.readouterr().err
    assert entries(setup) == []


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
    monkeypatch.setattr(install, "_free_gb", lambda folder: 29.9)
    assert setup(catalog_text(), "--id", "vid") == 3
    assert "under the 30 GB kept free" in capsys.readouterr().err


def test_a_failed_download_leaves_no_partial_file(setup, capsys):
    def broken(request, timeout):
        raise OSError("connection reset")
    assert setup(catalog_text(), "--id", "vid", open_with=broken) == 4
    assert not list(setup.models.rglob("*.partial"))


class Response(io.BytesIO):
    def __init__(self, data, length=None):
        super().__init__(data)
        self.headers = {} if length is None else {"Content-Length": str(length)}


def test_a_short_download_is_not_published_even_with_no_hash(setup, capsys):
    def short(request, timeout):
        return Response(DATA[:100], length=len(DATA))
    assert setup(catalog_text(sha=""), "--id", "vid", open_with=short) == 4
    assert "the server said" in capsys.readouterr().err
    assert not list(setup.models.rglob("*.safetensors*"))
    big = catalog_text(sha="").replace("size_gb: 0.00001", "size_gb: 2")
    assert setup(big, "--id", "vid") == 4                       # no length header: the catalog's size
    assert "the catalog says 2" in capsys.readouterr().err


def test_a_redirect_to_plain_http_is_refused():
    handler = install.HttpsOnly()
    request = install.urllib.request.Request("https://x/model.bin")
    with pytest.raises(install.InstallError, match="isn't https"):
        handler.redirect_request(request, None, 302, "Found", {}, "http://x/model.bin")


def test_free_space_that_cant_be_read_stops_the_install(setup, monkeypatch, capsys):
    monkeypatch.setattr(install, "_free_gb", lambda folder: None)
    assert setup(catalog_text(), "--id", "vid") == 3
    assert "couldn't be read" in capsys.readouterr().err


def test_files_finished_before_a_failure_are_recorded(setup):
    two = catalog_text().replace(
        '      licence: MIT',
        '        - {url: "https://x/second.bin", to: vae/s.safetensors, size_gb: 0.00001, sha256: "' + "0" * 64 + '"}\n'
        '      licence: MIT').replace("files: [{", "files:\n        - {").replace(SHA + '"}]', SHA + '"}')
    assert setup(two, "--id", "vid") == 4
    installed = [e for e in entries(setup) if e["action"] == "install"]
    assert [Path(f["file"]).name for e in installed for f in e["files"]] == ["m.safetensors"]


def test_one_install_at_a_time(setup, capsys):
    with install.install_lock(setup.tools):
        assert setup(catalog_text(), "--id", "vid") == 3
    assert "another install is running" in capsys.readouterr().err
    assert setup(catalog_text(), "--id", "vid") == 0              # released


def test_uninstall_deletes_only_what_the_installer_wrote_and_is_unchanged(setup, capsys):
    mine = setup.models / "diffusion_models" / "m.safetensors"
    mine.parent.mkdir(parents=True)
    mine.write_bytes(DATA)                                        # already there: not the hub's
    assert setup(catalog_text(), "--id", "vid") == 0
    assert setup(catalog_text(), "--id", "vid", "--uninstall") == 0
    assert mine.exists() and "KEPT" in capsys.readouterr().out

    mine.unlink()
    setup(catalog_text(), "--id", "vid")                          # now the hub writes it
    assert setup(catalog_text(), "--id", "vid", "--uninstall") == 0
    assert not mine.exists()
    assert "uninstall vid" in (setup.project / "notes" / "installs.md").read_text(encoding="utf-8")

    setup(catalog_text(), "--id", "vid")
    mine.write_bytes(b"changed by hand")
    assert setup(catalog_text(), "--id", "vid", "--uninstall") == 0
    assert mine.read_bytes() == b"changed by hand"


def test_the_installer_tool_builds_its_command(tmp_path):
    tool = Installer()
    args = tool.command_args({"id": "wan21-t2v-1.3b"}, tmp_path)
    assert args[0].endswith("install.py") and args[1:] == ["--id", "wan21-t2v-1.3b"]
    assert tool.command_args({"id": "x", "action": "uninstall"}, tmp_path)[-1] == "--uninstall"
    assert tool.command_args({"id": "x", "action": "auto"}, tmp_path)[-1] == "--auto"
    assert tool.command_args({"id": "x", "action": "uninstall-legacy"}, tmp_path)[-2:] == [
        "--uninstall", "--legacy"]
    assert tool.command_args({"id": "x", "action": "uninstall", "expect": "a" * 64}, tmp_path)[-2:] == [
        "--expect", "a" * 64]
    with pytest.raises(ParamError):
        tool.command_args({"id": "x", "action": "uninstall", "expect": "../x"}, tmp_path)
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


def test_network_failures_are_retried_with_backoff_and_retry_after(setup, capsys):
    import email.message
    tries = []

    def flaky(request, timeout):
        tries.append(1)
        if len(tries) == 1:
            raise OSError("connection reset")
        if len(tries) == 2:
            headers = email.message.Message()
            headers["Retry-After"] = "7"
            raise install.urllib.error.HTTPError(request.full_url, 503, "busy", headers, None)
        return io.BytesIO(DATA)
    assert setup(catalog_text(), "--id", "vid", open_with=flaky) == 0
    assert len(tries) == 3 and setup.sleeps[0] >= 5 and setup.sleeps[1] == 7


def test_a_missing_file_on_the_server_is_not_retried(setup, capsys):
    def gone(request, timeout):
        raise install.urllib.error.HTTPError(request.full_url, 404, "Not Found", None, None)
    assert setup(catalog_text(), "--id", "vid", open_with=gone) == 4
    assert "HTTP 404" in capsys.readouterr().err and setup.sleeps == []


def test_a_file_that_appears_during_the_download_is_left_alone(setup, capsys):
    dest = setup.models / "diffusion_models" / "m.safetensors"

    def racing(request, timeout):
        dest.write_bytes(b"someone else's")
        return io.BytesIO(DATA)
    assert setup(catalog_text(), "--id", "vid", open_with=racing) == 4
    assert dest.read_bytes() == b"someone else's"
    assert "appeared during the download" in capsys.readouterr().err
    assert [e["action"] for e in entries(setup)] == ["pending", "abort"]
    assert setup(catalog_text(), "--id", "vid", "--uninstall") == 0
    assert dest.read_bytes() == b"someone else's"


def test_a_journal_that_cant_be_written_fails_and_removes_the_file(setup, monkeypatch, capsys):
    real = install.journal

    def no_journal(log, action, *args):
        if action == "install":
            raise install.InstallError("the install log couldn't be written", 4)
        real(log, action, *args)
    monkeypatch.setattr(install, "journal", no_journal)
    assert setup(catalog_text(), "--id", "vid") == 4
    assert not (setup.models / "diffusion_models" / "m.safetensors").exists()
    assert not list((setup.models / "diffusion_models").glob(".*"))      # nothing left aside


def test_a_failed_log_write_never_removes_a_file_swapped_in(setup, monkeypatch):
    dest = setup.models / "diffusion_models" / "m.safetensors"
    real = install.journal

    def swap_then_fail(log, action, *args):
        if action == "install":
            dest.unlink()
            dest.write_bytes(b"someone else's")
            raise install.InstallError("the install log couldn't be written", 4)
        real(log, action, *args)
    monkeypatch.setattr(install, "journal", swap_then_fail)
    assert setup(catalog_text(), "--id", "vid") == 4
    assert dest.read_bytes() == b"someone else's"


def test_a_copy_put_back_by_hand_is_not_uninstalled(setup, capsys):
    dest = setup.models / "diffusion_models" / "m.safetensors"
    assert setup(catalog_text(), "--id", "vid") == 0
    dest.unlink()
    dest.write_bytes(DATA)                                        # same bytes, another file
    assert setup(catalog_text(), "--id", "vid", "--uninstall") == 0
    assert dest.read_bytes() == DATA and "KEPT" in capsys.readouterr().out


def test_a_file_swapped_in_while_uninstalling_is_put_back(setup, monkeypatch, capsys):
    dest = setup.models / "diffusion_models" / "m.safetensors"
    assert setup(catalog_text(), "--id", "vid") == 0
    real_rename = install.os.rename

    def swap_then_rename(src, dst):                               # replaced just before the move
        Path(src).unlink()
        Path(src).write_bytes(DATA)
        real_rename(src, dst)
    monkeypatch.setattr(install.os, "rename", swap_then_rename)
    assert setup(catalog_text(), "--id", "vid", "--uninstall") == 0
    assert dest.read_bytes() == DATA
    assert not list(dest.parent.glob("*.uninstall"))


def test_a_run_that_died_after_publishing_is_settled_next_time(setup, monkeypatch, capsys):
    dest = setup.models / "diffusion_models" / "m.safetensors"
    real = install.journal

    def die_after_link(log, action, *args):
        if action == "install":
            raise KeyboardInterrupt                               # killed: nothing else runs
        real(log, action, *args)
    monkeypatch.setattr(install, "journal", die_after_link)
    with pytest.raises(KeyboardInterrupt):
        setup(catalog_text(), "--id", "vid")
    monkeypatch.setattr(install, "journal", real)
    assert dest.exists()
    assert setup(catalog_text(), "--id", "vid", "--uninstall") == 0
    out = capsys.readouterr().out
    assert "RECOVERED" in out and "DELETED" in out and not dest.exists()


def test_only_logged_temporary_files_of_a_dead_run_are_cleaned_up(setup):
    folder = setup.models / "diffusion_models"
    folder.mkdir(parents=True)
    left, users = folder / ".m.safetensors.abc.partial", folder / ".m.safetensors.mine.partial"
    held, dest = folder / ".m.safetensors.x.uninstall", folder / "m.safetensors"
    for path in (left, users, held):
        path.write_bytes(b"x" * 100)
    install._temp(setup.tools / "installs.jsonl", "vid", left, same_as=left)
    install._temp(setup.tools / "installs.jsonl", "vid", held, back=dest, same_as=held)
    setup(catalog_text(), "--id", "vid", "--uninstall")
    assert not left.exists() and users.exists()
    assert not held.exists() and dest.read_bytes() == b"x" * 100  # put back


def test_a_logged_temporary_path_holding_another_file_is_left_alone(setup):
    folder = setup.models / "diffusion_models"
    folder.mkdir(parents=True)
    left = folder / ".m.safetensors.abc.partial"
    left.write_bytes(b"x")
    install._temp(setup.tools / "installs.jsonl", "vid", left, same_as=left)
    left.unlink()
    left.write_bytes(b"someone else's")                           # another file at that path
    setup(catalog_text(), "--id", "vid", "--uninstall")
    assert left.read_bytes() == b"someone else's"


def test_a_restore_that_stopped_after_linking_is_finished(setup, capsys):
    folder = setup.models / "diffusion_models"
    folder.mkdir(parents=True)
    held, dest = folder / ".m.safetensors.x.uninstall", folder / "m.safetensors"
    held.write_bytes(DATA)
    install._temp(setup.tools / "installs.jsonl", "vid", held, back=dest, same_as=held)
    install.os.link(held, dest)                                   # died before unlinking held
    setup(catalog_text(), "--id", "vid", "--uninstall")
    assert dest.read_bytes() == DATA and not held.exists()


def test_a_temp_file_that_cant_be_logged_is_removed_and_closed(setup, monkeypatch):
    real = install.journal
    temps = []

    def no_temp(log, action, option_id, files):
        if action == "temp":
            temps.append(files)
            if len(temps) == 2:                                   # the line with its identity
                raise install.InstallError("the install log couldn't be written", 4)
        real(log, action, option_id, files)
    monkeypatch.setattr(install, "journal", no_temp)
    assert setup(catalog_text(), "--id", "vid") == 4
    assert len(temps) == 2                                        # the file was opened
    assert not list((setup.models / "diffusion_models").iterdir())   # closed, so it could go


def test_a_failed_check_during_uninstall_puts_the_file_back(setup, monkeypatch):
    dest = setup.models / "diffusion_models" / "m.safetensors"
    assert setup(catalog_text(), "--id", "vid") == 0

    def unreadable(path):
        raise OSError("read error")
    monkeypatch.setattr(install, "sha256", unreadable)
    assert setup(catalog_text(), "--id", "vid", "--uninstall") == 4
    assert dest.read_bytes() == DATA
    assert not list(dest.parent.glob(".*"))


def test_an_entry_after_a_torn_log_line_is_readable(setup):
    setup.tools.mkdir()
    (setup.tools / "installs.jsonl").write_text('{"action": "inst', encoding="utf-8")
    assert setup(catalog_text(), "--id", "vid") == 0
    assert setup(catalog_text(), "--id", "vid", "--uninstall") == 0
    assert not (setup.models / "diffusion_models" / "m.safetensors").exists()


def test_a_log_that_cant_be_read_stops_uninstall(setup, capsys):
    assert setup(catalog_text(), "--id", "vid") == 0
    (setup.tools / "installs.jsonl").write_bytes(b"\xff\xfe not utf-8")
    assert setup(catalog_text(), "--id", "vid", "--uninstall") == 4
    assert "couldn't be read" in capsys.readouterr().err
    assert (setup.models / "diffusion_models" / "m.safetensors").exists()


def test_a_body_cut_off_mid_chunk_is_retried(setup):
    tries = []

    class Cut(io.BytesIO):
        def read(self, n=-1):
            raise install.http.client.IncompleteRead(b"partial", 10)

    def flaky(request, timeout):
        tries.append(1)
        return Cut() if len(tries) == 1 else io.BytesIO(DATA)
    assert setup(catalog_text(), "--id", "vid", open_with=flaky) == 0
    assert len(tries) == 2


@pytest.mark.parametrize("value, wait", [
    ("7", 7.0), ("-3", None), ("\u00b2", None), ("nan", None), ("soon", None), ("", None),
    ("Thu, 03 Dec 2026 12:00:30 GMT", 30.0), ("Thu, 03 Dec 2026 11:00:00 GMT", 0.0),
])
def test_retry_after_takes_seconds_or_a_date(value, wait):
    import email.message
    headers = email.message.Message()
    headers["Retry-After"] = value
    error = install.urllib.error.HTTPError("https://x", 503, "busy", headers, None)
    now = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
    assert install._retry_after(error, now) == wait


def test_a_reused_file_id_without_the_hubs_mark_is_kept(setup, monkeypatch, capsys):
    dest = setup.models / "diffusion_models" / "m.safetensors"
    assert setup(catalog_text(), "--id", "vid") == 0
    logged = entries(setup)[-1]["files"][0]
    dest.unlink()
    dest.write_bytes(DATA)                                        # same bytes, a new file
    monkeypatch.setattr(install, "identity",                     # and the same file ID
                        lambda path: {"dev": logged["dev"], "ino": logged["ino"]})
    assert setup(catalog_text(), "--id", "vid", "--uninstall") == 0
    assert dest.read_bytes() == DATA and "KEPT" in capsys.readouterr().out


def legacy_log(setup, dest):
    setup.tools.mkdir(exist_ok=True)
    line = json.dumps({"time": "2026-12-01T00:00:00+00:00", "action": "install", "id": "vid",
                       "new_gb": 0, "files": [{"file": str(dest), "sha256": SHA, "bytes": len(DATA)}]})
    (setup.tools / "installs.jsonl").write_text(line + chr(10), encoding="utf-8")


def test_files_logged_before_identities_are_listed_and_removed_only_on_request(setup, capsys):
    dest = setup.models / "diffusion_models" / "m.safetensors"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(DATA)
    legacy_log(setup, dest)
    assert setup(catalog_text(), "--id", "vid", "--uninstall") == 0
    out = capsys.readouterr().out
    assert "LEGACY" in out and "uninstall-legacy" in out and "Nothing" not in out and dest.exists()
    assert setup(catalog_text(), "--id", "vid", "--uninstall", "--legacy") == 0
    assert not dest.exists() and "DELETED" in capsys.readouterr().out


def test_a_legacy_entry_with_a_file_id_must_match_it(setup, capsys):
    dest = setup.models / "diffusion_models" / "m.safetensors"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(DATA)
    st = dest.stat()
    setup.tools.mkdir()
    line = json.dumps({"time": "2026-12-01T00:00:00+00:00", "action": "install", "id": "vid",
                       "files": [{"file": str(dest), "sha256": SHA, "bytes": len(DATA),
                                  "dev": st.st_dev, "ino": st.st_ino + 1}]})   # another file
    (setup.tools / "installs.jsonl").write_text(line + chr(10), encoding="utf-8")
    assert setup(catalog_text(), "--id", "vid", "--uninstall", "--legacy") == 0
    assert dest.read_bytes() == DATA and "KEPT" in capsys.readouterr().out


def test_a_file_that_couldnt_be_marked_needs_legacy_to_remove(setup, monkeypatch, capsys):
    dest = setup.models / "diffusion_models" / "m.safetensors"

    def no_mark(path, token):
        raise OSError("not supported")
    monkeypatch.setattr(install, "_store_mark", no_mark)
    assert setup(catalog_text(), "--id", "vid") == 0
    assert "WARNING" in capsys.readouterr().out
    assert setup(catalog_text(), "--id", "vid", "--uninstall") == 0
    assert dest.exists() and "LEGACY" in capsys.readouterr().out
    assert setup(catalog_text(), "--id", "vid", "--uninstall", "--legacy") == 0
    assert not dest.exists()


def test_a_legacy_file_that_changed_is_kept_even_with_legacy(setup, capsys):
    dest = setup.models / "diffusion_models" / "m.safetensors"
    dest.parent.mkdir(parents=True)
    dest.write_bytes(b"changed")
    legacy_log(setup, dest)
    assert setup(catalog_text(), "--id", "vid", "--uninstall", "--legacy") == 0
    assert dest.read_bytes() == b"changed" and not list(dest.parent.glob(".*"))


def test_a_temp_file_made_but_not_yet_logged_with_its_identity_is_removed(setup):
    folder = setup.models / "diffusion_models"
    folder.mkdir(parents=True)
    left = folder / ".m.safetensors.0123.partial"
    install._temp(setup.tools / "installs.jsonl", "vid", left)    # logged before it existed
    left.write_bytes(b"")                                         # killed right after creating it
    setup(catalog_text(), "--id", "vid", "--uninstall")
    assert not left.exists()


def test_a_file_at_a_path_logged_only_by_intent_is_kept_unless_empty(setup):
    folder = setup.models / "diffusion_models"
    folder.mkdir(parents=True)
    left = folder / ".m.safetensors.0123.partial"
    install._temp(setup.tools / "installs.jsonl", "vid", left)
    left.write_bytes(b"someone else's")
    setup(catalog_text(), "--id", "vid", "--uninstall")
    assert left.read_bytes() == b"someone else's"


def test_a_path_taken_before_creation_is_not_claimed(setup, monkeypatch):
    real_open = install.os.open

    def taken(path, *args):
        Path(path).write_bytes(b"")                               # someone got there first
        return real_open(path, *args)
    monkeypatch.setattr(install.os, "open", taken)
    assert setup(catalog_text(), "--id", "vid") == 4
    monkeypatch.setattr(install.os, "open", real_open)
    left = list((setup.models / "diffusion_models").glob("*.partial"))
    setup(catalog_text(), "--id", "vid", "--uninstall")
    assert left and all(path.exists() for path in left)          # intent cancelled: not ours


def test_a_rollback_that_stopped_puts_the_moved_file_back(setup, capsys):
    folder = setup.models / "diffusion_models"
    folder.mkdir(parents=True)
    spare, dest = folder / ".m.safetensors.x.rollback", folder / "m.safetensors"
    spare.write_bytes(b"someone else's")                          # a replacement the rollback moved
    other = folder / "other"
    other.write_bytes(b"the download")
    install._temp(setup.tools / "installs.jsonl", "vid", spare, back=dest, same_as=other)
    setup(catalog_text(), "--id", "vid", "--uninstall")
    assert dest.read_bytes() == b"someone else's" and not spare.exists()


def test_a_symlink_at_the_destination_never_counts_as_put_back(setup, tmp_path):
    folder = setup.models / "diffusion_models"
    folder.mkdir(parents=True)
    held, dest = folder / ".m.safetensors.x.uninstall", folder / "m.safetensors"
    held.write_bytes(DATA)
    try:
        dest.symlink_to(held)
    except OSError:
        pytest.skip("no symlinks here without developer mode")
    install._temp(setup.tools / "installs.jsonl", "vid", held, back=dest, same_as=held)
    setup(catalog_text(), "--id", "vid", "--uninstall")
    assert held.read_bytes() == DATA


def test_a_folder_moved_aside_goes_back(setup, monkeypatch, capsys):
    monkeypatch.setattr(install, "RENAME_NEVER_REPLACES", True)
    folder = setup.models / "diffusion_models"
    held, dest = folder / ".m.safetensors.x.uninstall", folder / "m.safetensors"
    held.mkdir(parents=True)
    install._temp(setup.tools / "installs.jsonl", "vid", held, back=dest)
    assert setup(catalog_text(), "--id", "vid", "--uninstall") == 0
    assert dest.is_dir() and not held.exists()


def test_a_failed_delete_during_uninstall_puts_the_file_back(setup, monkeypatch):
    dest = setup.models / "diffusion_models" / "m.safetensors"
    assert setup(catalog_text(), "--id", "vid") == 0
    real_unlink = Path.unlink
    fails = []

    def locked_once(self, *args, **kwargs):
        if self.name.endswith(".uninstall") and not fails:
            fails.append(self)
            raise PermissionError("in use")
        return real_unlink(self, *args, **kwargs)
    monkeypatch.setattr(Path, "unlink", locked_once)
    assert setup(catalog_text(), "--id", "vid", "--uninstall") == 4
    assert dest.read_bytes() == DATA
    assert not list(dest.parent.glob(".*"))                       # the held link is gone
    held = [e for e in (json.loads(line) for line in
            (setup.tools / "installs.jsonl").read_text(encoding="utf-8").splitlines())
            if e["files"][0]["file"].endswith(".uninstall")]
    assert [e["action"] for e in held] == ["temp", "temp_done"]


def test_a_destination_whose_restore_is_stuck_is_left_alone(setup, monkeypatch, capsys):
    folder = setup.models / "diffusion_models"
    dest = folder / "m.safetensors"
    assert setup(catalog_text(), "--id", "vid") == 0
    held = folder / ".m.safetensors.x.uninstall"
    install._temp(setup.tools / "installs.jsonl", "vid", held, back=dest, same_as=dest)
    install.os.link(dest, held)                                   # restored, held not removed yet
    real_unlink = Path.unlink

    def locked(self, *args, **kwargs):
        if self.name.endswith(".uninstall"):
            raise PermissionError("in use")
        return real_unlink(self, *args, **kwargs)
    monkeypatch.setattr(Path, "unlink", locked)
    assert setup(catalog_text(), "--id", "vid", "--uninstall") == 4
    assert "isn't settled yet" in capsys.readouterr().err and dest.exists()
    monkeypatch.setattr(Path, "unlink", real_unlink)              # the lock clears
    assert setup(catalog_text(), "--id", "vid", "--uninstall") == 0
    assert not dest.exists() and not held.exists()
    assert setup(catalog_text(), "--id", "vid", "--uninstall") == 0
    assert not dest.exists()                                      # and it doesn't come back


def test_where_a_folder_cant_be_put_back_safely_its_place_stays_blocked(setup, monkeypatch, capsys):
    monkeypatch.setattr(install, "RENAME_NEVER_REPLACES", False)
    folder = setup.models / "diffusion_models"
    held, dest = folder / ".m.safetensors.x.uninstall", folder / "m.safetensors"
    held.mkdir(parents=True)
    install._temp(setup.tools / "installs.jsonl", "vid", held, back=dest)
    assert setup(catalog_text(), "--id", "vid") == 4
    assert "isn't settled yet" in capsys.readouterr().err
    assert held.is_dir() and not dest.exists() and setup.calls == []


@pytest.mark.skipif(install.os.name != "nt", reason="case-insensitive paths")
def test_a_stuck_destination_is_matched_whatever_its_case(setup, monkeypatch, capsys):
    monkeypatch.setattr(install, "RENAME_NEVER_REPLACES", False)
    folder = setup.models / "diffusion_models"
    held = folder / ".m.safetensors.x.uninstall"
    held.mkdir(parents=True)
    install._temp(setup.tools / "installs.jsonl", "vid", held, back=folder / "M.SAFETENSORS")
    assert setup(catalog_text(), "--id", "vid") == 4
    assert "isn't settled yet" in capsys.readouterr().err


def test_uninstall_deletes_nothing_if_the_files_changed_since_confirmed(setup, capsys):
    dest = setup.models / "diffusion_models" / "m.safetensors"
    assert setup(catalog_text(), "--id", "vid") == 0
    log = setup.tools / "installs.jsonl"
    assert setup(catalog_text(), "--id", "vid", "--uninstall", "--expect", "0" * 64) == 4
    assert dest.exists() and "changed since you confirmed" in capsys.readouterr().err
    token = install.confirm_token(log, "vid")
    assert setup(catalog_text(), "--id", "vid", "--uninstall", "--expect", token) == 0
    assert not dest.exists()


def test_uninstall_waits_for_the_gpu_lock_and_gives_up_without_deleting(setup, monkeypatch, tmp_path, capsys):
    from app import heavy_lock
    config = heavy_lock.LockConfig(lock_dir=tmp_path / "lock", wait_s=0)
    monkeypatch.setattr(install.heavy_lock, "load_config", lambda *a, **k: config)
    assert setup(catalog_text(), "--id", "vid") == 0
    with heavy_lock.HeavyLock("comfy", config):                  # a ComfyUI job is running
        assert setup(catalog_text(), "--id", "vid", "--uninstall") == 3
    assert "heavy job is still running" in capsys.readouterr().err
    assert (setup.models / "diffusion_models" / "m.safetensors").exists()


def test_the_journal_lives_in_comfyuis_folder_without_a_tools_root(tmp_path):
    settings = tf.Settings(comfyui_models=tmp_path / "models")
    assert tf.install_log(settings) == tmp_path / "models" / "installs.jsonl"
    assert tf.install_log(tf.Settings()) is None
    assert tf.install_log(tf.Settings(comfyui_models=tmp_path, tools_root=tmp_path / "t")) == tmp_path / "t" / "installs.jsonl"


def test_a_reinstall_at_the_same_paths_needs_a_new_confirmation(setup, capsys):
    log = setup.tools / "installs.jsonl"
    assert setup(catalog_text(), "--id", "vid") == 0
    old = install.confirm_token(log, "vid")
    assert setup(catalog_text(), "--id", "vid", "--uninstall") == 0
    assert setup(catalog_text(), "--id", "vid") == 0                  # same path, a new install
    assert install.confirm_token(log, "vid") != old
    assert setup(catalog_text(), "--id", "vid", "--uninstall", "--expect", old) == 4
    assert (setup.models / "diffusion_models" / "m.safetensors").exists()


def test_an_automatic_install_checks_the_rules_again_under_the_lock(setup, capsys):
    assert setup(catalog_text(), "--id", "vid", "--auto") == 4      # auto_install is off in these settings
    assert "not installed by itself: automatic installs are off" in capsys.readouterr().err
    assert setup.calls == [] and not (setup.models / "diffusion_models" / "m.safetensors").exists()


def test_the_daily_limit_reads_the_journal_in_comfyui_models_without_tools_root(tmp_path):
    now = datetime(2026, 12, 3, 12, tzinfo=timezone.utc)
    line = {"time": (now - timedelta(hours=2)).isoformat(), "action": "install", "id": "a", "new_gb": 24}
    (tmp_path / "installs.jsonl").write_text(json.dumps(line) + "\n", encoding="utf-8")
    big = option(files=[{"url": "https://x", "to": "a", "size_gb": 2, "sha256": "ab"}])
    reasons = tf.auto_reasons(big, tf.AutoRules(enabled=True), tf.Settings(comfyui_models=tmp_path), now)
    assert reasons == ["24 GB installed in the last 24 hours; this would pass the 25 GB a day"]


SHARED_TEXT = """
image_to_video:
  free:
    - id: vid2
      what: a second model sharing the first one's file
      method: comfy_models
      files:
        - {url: "https://x/model.bin", to: "diffusion_models/m.safetensors", size_gb: 0.00001, sha256: "%s"}
        - {url: "https://x/other.bin", to: "vae/o.safetensors", size_gb: 0.00001, sha256: "%s"}
      licence: MIT
""" % (SHA, SHA)


def test_a_shared_file_is_handed_over_and_goes_with_the_last_option(setup, capsys):
    text = catalog_text() + SHARED_TEXT
    shared = setup.models / "diffusion_models" / "m.safetensors"
    assert setup(text, "--id", "vid") == 0                       # vid downloads the shared file
    assert setup(text, "--id", "vid2") == 0                      # vid2 keeps it ("HAVE") and adds its own
    log = setup.models.parent / "tools" / "installs.jsonl"
    before = tf.installed_gb_since(log, datetime.now(timezone.utc) - timedelta(days=1))
    assert setup(text, "--id", "vid", "--uninstall") == 0
    assert shared.exists() and "so it is vid2's now" in capsys.readouterr().out
    assert tf.installed_gb_since(log, datetime.now(timezone.utc) - timedelta(days=1)) == before
    assert setup(text, "--id", "vid2", "--uninstall") == 0       # the last one using it takes it along
    assert not (setup.models / "vae" / "o.safetensors").exists() and not shared.exists()


def test_a_shared_file_stays_with_its_owner_when_the_other_goes_first(setup, capsys):
    text = catalog_text() + SHARED_TEXT
    shared = setup.models / "diffusion_models" / "m.safetensors"
    assert setup(text, "--id", "vid") == 0
    assert setup(text, "--id", "vid2") == 0
    assert setup(text, "--id", "vid2", "--uninstall") == 0
    assert shared.exists() and not (setup.models / "vae" / "o.safetensors").exists()
    assert setup(text, "--id", "vid", "--uninstall") == 0
    assert not shared.exists()
