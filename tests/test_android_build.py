import os
import subprocess
import zipfile
from pathlib import Path
from datetime import datetime, timezone
from unittest.mock import Mock

import pytest
import yaml

from app.tools import android_build
from app.tools.android_build import AndroidBuild
from app.tools.base import EXIT_BAD_INPUT, ParamError

WRAPPER = "gradlew.bat" if os.name == "nt" else "gradlew"
PREFIX = "ORG_GRADLE_PROJECT_android.injected.signing."


@pytest.fixture(autouse=True)
def signing_works(monkeypatch):
    """Signing behaviour is tested on every OS; one test turns it off."""
    monkeypatch.setattr(android_build, "SIGNING_WORKS", True)


@pytest.fixture
def project(tmp_path):
    folder = tmp_path / "Android project"
    (folder / "android").mkdir(parents=True)
    (folder / "android" / WRAPPER).touch()
    return folder


@pytest.fixture
def runner(monkeypatch):
    runner = Mock(return_value=_result(stdout="BUILD SUCCESSFUL\n"))
    monkeypatch.setattr(android_build, "run_command", runner)
    return runner


def _result(exit_code=0, stdout="", stderr=""):
    return android_build.make_result(
        "android_build", datetime.now(timezone.utc), exit_code, stdout, stderr,
    )


def _configure_signing(tmp_path, monkeypatch, **overrides):
    monkeypatch.setattr(android_build, "ROOT", tmp_path)
    path = tmp_path / "private" / "signing.yaml"
    path.parent.mkdir()
    keystore = tmp_path / "release.jks"
    keystore.touch()
    settings = {
        "keystore": keystore.name, "store_password": "store secret", "alias": "release",
        **overrides,
    }
    return path, keystore, settings


def _bundle(path, signed=True):
    """A fake AAB: a zip, with a JAR signature block when signed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("base/manifest/AndroidManifest.xml", "x")
        if signed:
            archive.writestr("META-INF/KEY0.RSA", "x")
    return path


def _java(home):
    """A fake JDK: home/bin/java(.exe)."""
    java = home / "bin" / ("java.exe" if os.name == "nt" else "java")
    java.parent.mkdir(parents=True, exist_ok=True)
    java.touch()
    return java


def test_debug_runs_in_gradle_folder_and_reports_newest_apk(project, runner, tmp_path):
    gradle = project / "android"
    outputs = gradle / "app/build/outputs/apk/debug"
    outputs.mkdir(parents=True)
    older, newest = outputs / "old.apk", outputs / "new.apk"
    older.touch()
    os.utime(older, (1, 1))
    newest.write_bytes(b"x" * 1_000_000)
    (outputs / "directory.apk").mkdir()
    java, sdk = tmp_path / "Java Home", tmp_path / "Android SDK"
    _java(java)
    sdk.mkdir()
    tool = AndroidBuild()
    tool.configure({"java_home": str(java), "android_home": str(sdk)})

    args = ["assembleDebug", "--console", "plain", "--no-daemon"]
    command = subprocess.list2cmdline([str(gradle / WRAPPER), *args])
    assert tool.command_line("", project) == command
    result = tool.run("", project)

    runner.assert_called_once_with("android_build", str(gradle / WRAPPER), args, gradle,
                                   tool.run_timeout_s, env={"JAVA_HOME": str(java), "ANDROID_HOME": str(sdk)})
    assert result.exit_code == 0
    assert result.command == command
    assert result.stdout.splitlines()[-1] == "Built: android/app/build/outputs/apk/debug/new.apk (1.00 MB)"


def test_aab_uses_project_overrides_and_keeps_passwords_out_of_output(project, runner, tmp_path, monkeypatch):
    path, keystore, defaults = _configure_signing(
        tmp_path, monkeypatch, store_password="default secret", key_password="store secret-key",
    )
    path.write_text(yaml.safe_dump({
        "default": defaults,
        "projects": {project.name: {"alias": "project-release", "store_password": "store secret", "keystore": ""}},
    }), encoding="utf-8")
    gradle = project / "mobile" / "native"
    outputs = gradle / "app/build/outputs/bundle/release"
    _bundle(outputs / "app.aab")
    (gradle / WRAPPER).touch()
    runner.return_value = _result(stdout="Gradle printed store secret-key", stderr="store secret")
    tool = AndroidBuild()
    tool.configure({"signing_file": "private/signing.yaml"})
    text = "kind=aab\ndir=mobile/native"
    args = ["bundleRelease", "--console", "plain", "--no-daemon"]

    preview = tool.command_line(text, project)
    runner.assert_not_called()
    result = tool.run(text, project)

    runner.assert_called_once_with("android_build", str(gradle / WRAPPER), args, gradle,
                                   tool.run_timeout_s, env={
        PREFIX + "store.file": str(keystore),
        PREFIX + "store.password": "store secret",
        PREFIX + "key.alias": "project-release",
        PREFIX + "key.password": "store secret-key",
    })
    assert result.exit_code == 0
    assert result.command == preview == subprocess.list2cmdline([str(gradle / WRAPPER), *args])
    assert "Built: mobile/native/app/build/outputs/bundle/release/app.aab (0.00 MB)" in result.stdout
    assert result.stdout.endswith("Signed with alias project-release")
    for output in (result.stdout, result.stderr, result.command, preview, " ".join(args)):
        assert "store secret" not in output

    path.write_text(yaml.safe_dump({"default": defaults}), encoding="utf-8")
    tool.run(text, project)
    assert runner.call_args.kwargs["env"][PREFIX + "key.alias"] == defaults["alias"]
    assert runner.call_args.kwargs["env"][PREFIX + "store.password"] == defaults["store_password"]


def test_success_without_an_artifact_preserves_exit_code_and_inherits_env(project, runner):
    result = AndroidBuild().run("dir=android", project)

    assert result.exit_code == 0
    assert "No build artifact found" in result.stdout
    assert runner.call_args.kwargs["env"] is None


@pytest.mark.parametrize("text, problem", [
    ("dir=../other", "inside the project"),
    ("dir={outside}", "inside the project"),
    ("dir=missing", "No Gradle wrapper in missing/"),
    ("kind=release", "kind must be debug or aab"),
    ("password=wrong", "Unknown parameter password"),
])
def test_bad_gradle_input_runs_nothing(project, runner, tmp_path, text, problem):
    text = text.format(outside=tmp_path / "other")
    tool = AndroidBuild()
    with pytest.raises(ParamError, match=problem):
        tool.command_line(text, project)
    result = tool.run(text, project)

    assert result.exit_code == EXIT_BAD_INPUT
    assert problem in result.stderr
    runner.assert_not_called()


@pytest.mark.parametrize("settings, problem", [
    (None, "No Android signing file"),
    ({"keystore": ""}, "set keystore"),
    ({"keystore": "missing.jks"}, "make sure its drive is mounted"),
    ({"store_password": ""}, "set store_password"),
])
def test_bad_signing_config_runs_nothing(project, runner, tmp_path, monkeypatch, settings, problem):
    path, _, defaults = _configure_signing(tmp_path, monkeypatch)
    if settings is not None:
        path.write_text(yaml.safe_dump({"default": {**defaults, **settings}}), encoding="utf-8")
    tool = AndroidBuild()
    tool.configure({"signing_file": str(path)})

    with pytest.raises(ParamError, match=problem):
        tool.command_line("kind=aab", project)
    result = tool.run("kind=aab", project)

    assert result.exit_code == EXIT_BAD_INPUT
    assert problem in result.stderr
    runner.assert_not_called()


@pytest.mark.parametrize("aliases", [[], ["one, signing"], ["first", "second"]])
def test_alias_discovery_uses_keytool_with_a_password_in_its_env(
    project, runner, tmp_path, monkeypatch, aliases,
):
    path, keystore, defaults = _configure_signing(tmp_path, monkeypatch, alias="")
    path.write_text(yaml.safe_dump({"default": defaults}), encoding="utf-8")
    entries = [f"{alias}, Dec 6, 2026, PrivateKeyEntry," for alias in aliases]
    entries.append("cert, Dec 6, 2026, trustedCertEntry,")
    runner.side_effect = [_result(stdout="\n".join(entries)), _result()]
    tool = AndroidBuild()
    tool.configure({"signing_file": str(path)})
    keytool = tmp_path / "jdk" / "bin" / ("keytool.exe" if os.name == "nt" else "keytool")
    tool._find_java_program = Mock(return_value=str(keytool))
    _bundle(project / "android/app/build/outputs/bundle/release/app-release.aab")

    result = tool.run("kind=aab", project)

    tool._find_java_program.assert_called_once_with("keytool")
    keytool_call = runner.call_args_list[0]
    _, executable, args, folder, _ = keytool_call.args
    assert executable == str(keytool)
    assert folder == project / "android"
    assert args[-5:] == ["-list", "-keystore", str(keystore), "-storepass:env", "AGENT_HUB_KEYTOOL_STOREPASS"]
    assert keytool_call.kwargs["env"] == {"AGENT_HUB_KEYTOOL_STOREPASS": defaults["store_password"]}
    if len(aliases) == 1:
        assert result.exit_code == 0
        assert runner.call_count == 2
        assert runner.call_args.kwargs["env"][PREFIX + "key.alias"] == aliases[0]
        assert runner.call_args.kwargs["env"][PREFIX + "key.password"] == defaults["store_password"]
        assert f"Signed with alias {aliases[0]}" in result.stdout
    else:
        assert result.exit_code == EXIT_BAD_INPUT
        assert runner.call_count == 1
        assert (", ".join(aliases) or "none") in result.stderr
        assert "Set alias" in result.stderr


def test_available_checks_configured_java_then_inherited_java_and_path(monkeypatch, tmp_path):
    configured, inherited = tmp_path / "configured", tmp_path / "inherited"
    java = "java.exe" if os.name == "nt" else "java"
    configured_java = str(configured / "bin" / java)
    inherited_java = str(inherited / "bin" / java)
    _java(configured)
    monkeypatch.setenv("JAVA_HOME", str(inherited))
    found = {configured_java, inherited_java, "java"}
    which = Mock(side_effect=lambda executable: executable if executable in found else None)
    monkeypatch.setattr(android_build.shutil, "which", which)
    tool = AndroidBuild()
    tool.configure({"java_home": str(configured)})

    for expected in [configured_java, inherited_java, "java"]:
        assert tool.available()
        assert which.call_args.args == (expected,)
        found.remove(expected)
    assert not tool.available()


def test_an_unsigned_bundle_fails_instead_of_reporting_signed(project, runner, tmp_path, monkeypatch):
    path, _, defaults = _configure_signing(tmp_path, monkeypatch)
    path.write_text(yaml.safe_dump({"default": defaults}), encoding="utf-8")
    _bundle(project / "android/app/build/outputs/bundle/release/app-release.aab", signed=False)
    tool = AndroidBuild()
    tool.configure({"signing_file": str(path)})

    result = tool.run("kind=aab", project)

    assert result.exit_code != 0
    assert "not signed" in result.stderr
    assert "Signed with alias" not in result.stdout


def test_signed_bundles_are_refused_where_gradlew_drops_the_settings(project, runner, tmp_path, monkeypatch):
    path, _, defaults = _configure_signing(tmp_path, monkeypatch)
    path.write_text(yaml.safe_dump({"default": defaults}), encoding="utf-8")
    monkeypatch.setattr(android_build, "SIGNING_WORKS", False)
    tool = AndroidBuild()
    tool.configure({"signing_file": str(path)})

    assert "Windows only" in tool.signing_problem(project)
    result = tool.run("kind=aab", project)
    assert result.exit_code == EXIT_BAD_INPUT
    runner.assert_not_called()


def test_the_menu_hears_about_a_bad_signing_file_or_a_missing_keytool(project, tmp_path, monkeypatch):
    path, _, defaults = _configure_signing(tmp_path, monkeypatch)
    path.write_text("default:\n  store_password: 2026-02-30\n", encoding="utf-8")   # not a date
    tool = AndroidBuild()
    tool.configure({"signing_file": str(path)})
    assert "Could not read Android signing settings" in tool.signing_problem(project)

    path.write_text(yaml.safe_dump({"default": {**defaults, "alias": ""}}), encoding="utf-8")
    tool._find_java_program = Mock(return_value=None)
    assert "No keytool found" in tool.signing_problem(project)


def test_a_missing_configured_jdk_is_not_passed_to_gradle(project, runner, tmp_path):
    tool = AndroidBuild()
    tool.configure({"java_home": str(tmp_path / "no such jdk"), "android_home": str(tmp_path / "no sdk"),
                    "signing_file": "  "})

    tool.run("", project)

    assert runner.call_args.kwargs["env"] is None
    assert tool.signing_file == android_build.ROOT / android_build.SIGNING_FILE


def test_a_relative_workdir_still_finds_the_project_entry(project, runner, tmp_path, monkeypatch):
    path, _, defaults = _configure_signing(tmp_path, monkeypatch)
    path.write_text(yaml.safe_dump({
        "default": defaults, "projects": {project.name: {"alias": "mine"}},
    }), encoding="utf-8")
    tool = AndroidBuild()
    tool.configure({"signing_file": str(path)})
    monkeypatch.chdir(project)

    tool.run("kind=aab", Path("."))

    assert runner.call_args.kwargs["env"][PREFIX + "key.alias"] == "mine"


def test_blank_overrides_keep_the_default_and_non_strings_are_refused(project, runner, tmp_path, monkeypatch):
    path, keystore, defaults = _configure_signing(tmp_path, monkeypatch)
    path.write_text(yaml.safe_dump({
        "default": defaults, "projects": {project.name: {"keystore": "   ", "alias": " "}},
    }), encoding="utf-8")
    tool = AndroidBuild()
    tool.configure({"signing_file": str(path)})

    tool.run("kind=aab", project)
    assert runner.call_args.kwargs["env"][PREFIX + "store.file"] == str(keystore)
    assert runner.call_args.kwargs["env"][PREFIX + "key.alias"] == defaults["alias"]

    path.write_text(yaml.safe_dump({
        "default": defaults, "projects": {project.name: {"store_password": 0}},
    }), encoding="utf-8")
    runner.reset_mock()
    result = tool.run("kind=aab", project)
    assert result.exit_code == EXIT_BAD_INPUT
    assert "quoted string" in result.stderr
    runner.assert_not_called()
