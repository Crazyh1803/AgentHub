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
    (folder / "android/app").mkdir()
    (folder / "android/app/build.gradle").write_text(          # a version for AABs to bump
        "android {\n  defaultConfig {\n    versionCode 1\n    versionName '1.0'\n  }\n}\n", encoding="utf-8")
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
    assert "Built: android/app/build/outputs/apk/debug/new.apk (1.00 MB)" in result.stdout.splitlines()
    assert result.stdout.splitlines()[-1] == "Version 1.0 (code 1) in android/app/build.gradle"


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
    (gradle / "app/build.gradle").write_text("versionCode 1\nversionName '1.0'\n", encoding="utf-8")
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
    assert "Signed with alias project-release" in result.stdout.splitlines()
    assert result.stdout.endswith("Version 1.0 (code 1 -> 2) in mobile/native/app/build.gradle")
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


# Round 2: Flutter apps and the versionCode bump (app/android_version.py is
# replaced by a fake here; it has its own tests).

class FakeVersions:
    """Stands in for app.android_version: a code and name in memory."""
    class VersionError(ValueError):
        pass

    def __init__(self, code=11, name="1.0.5", missing=False):
        self.code, self.name, self.missing, self.writes = code, name, missing, []

    def _now(self):
        from app.android_version import Version
        return Version(self.code, self.name, "flutter", "pubspec.yaml")

    def read(self, folder, gradle_dir="android"):
        return None if self.missing else self._now()

    def bump(self, folder, gradle_dir="android"):
        if self.missing:
            raise self.VersionError("No Android version found")
        old = self._now()
        self.code += 1
        return old, self._now()

    def restore_code(self, folder, code, gradle_dir="android"):
        self.writes.append((code, self.name))
        self.code = code
        return self._now()


@pytest.fixture
def versions(monkeypatch):
    fake = FakeVersions()
    monkeypatch.setattr(android_build, "android_version", fake)
    return fake


def _flutter(project):
    (project / "pubspec.yaml").write_text("name: app\nversion: 1.0.5+11\nflutter:\n  uses-material-design: true\n",
                                          encoding="utf-8")


def _signed_tool(tmp_path, monkeypatch):
    path, _, defaults = _configure_signing(tmp_path, monkeypatch)
    path.write_text(yaml.safe_dump({"default": defaults}), encoding="utf-8")
    tool = AndroidBuild()
    tool.configure({"signing_file": str(path)})
    return tool


def test_a_flutter_app_builds_with_flutter_from_the_project_folder(project, runner, versions, monkeypatch):
    _flutter(project)
    monkeypatch.setattr(android_build.shutil, "which",
                        lambda name: "C:/flutter/bin/flutter.bat" if name == "flutter" else None)
    apk = project / "build/app/outputs/flutter-apk/app-debug.apk"
    apk.parent.mkdir(parents=True)
    apk.write_bytes(b"x")

    result = AndroidBuild().run("kind=debug", project)

    _, program, args, cwd, _ = runner.call_args.args
    assert (program, args, cwd) == ("C:/flutter/bin/flutter.bat", ["build", "apk", "--debug"], project.resolve())
    assert "Built: build/app/outputs/flutter-apk/app-debug.apk" in result.stdout
    assert "Version 1.0.5 (code 11) in pubspec.yaml" in result.stdout
    assert versions.code == 11                       # a debug APK never bumps


def test_flutter_missing_or_a_gradle_dir_is_refused(project, runner, monkeypatch):
    _flutter(project)
    monkeypatch.setattr(android_build.shutil, "which", lambda name: None)
    assert "Flutter was not found" in AndroidBuild().run("", project).stderr
    assert "dir= is for Gradle apps" in AndroidBuild().run("dir=mobile", project).stderr
    runner.assert_not_called()


def test_a_signed_aab_adds_one_to_the_version_and_keeps_it(project, runner, versions, tmp_path, monkeypatch):
    tool = _signed_tool(tmp_path, monkeypatch)
    _bundle(project / "android/app/build/outputs/bundle/release/app-release.aab")

    result = tool.run("kind=aab", project)

    assert result.exit_code == 0
    assert versions.code == 12 and versions.writes == []
    assert "Version 1.0.5 (code 11 -> 12) in pubspec.yaml" in result.stdout


@pytest.mark.parametrize("outcome", ["gradle fails", "unsigned", "no bundle"])
def test_a_failed_aab_puts_the_version_back(project, runner, versions, tmp_path, monkeypatch, outcome):
    tool = _signed_tool(tmp_path, monkeypatch)
    bundle = project / "android/app/build/outputs/bundle/release/app-release.aab"
    if outcome == "gradle fails":
        runner.return_value = _result(exit_code=1, stderr="BUILD FAILED")
    elif outcome == "unsigned":
        _bundle(bundle, signed=False)

    result = tool.run("kind=aab", project)

    assert result.exit_code != 0
    assert versions.writes == [(11, "1.0.5")] and versions.code == 11
    assert "versionCode put back to 11" in result.stdout + result.stderr


def test_an_aab_without_a_version_is_refused_before_building(project, runner, versions, tmp_path, monkeypatch):
    tool = _signed_tool(tmp_path, monkeypatch)
    versions.missing = True

    result = tool.run("kind=aab", project)

    assert result.exit_code == EXIT_BAD_INPUT
    assert "Can't add 1 to versionCode" in result.stderr
    runner.assert_not_called()


def test_flutter_without_developer_mode_says_how_to_fix_it(project, runner):
    runner.return_value = _result(exit_code=1, stdout="Building with plugins requires symlink support.")
    result = AndroidBuild().run("", project)
    assert "Developer Mode" in result.stderr


def test_a_flutter_aab_is_signed_and_bumps_pubspec(project, runner, tmp_path, monkeypatch):
    from app import android_version
    _flutter(project)
    monkeypatch.setattr(android_build.shutil, "which",
                        lambda name: "C:/flutter/bin/flutter.bat" if name == "flutter" else None)
    tool = _signed_tool(tmp_path, monkeypatch)
    _bundle(project / "build/app/outputs/bundle/release/app-release.aab")

    result = tool.run("kind=aab", project)

    _, program, args, cwd, _ = runner.call_args.args
    assert args == ["build", "appbundle", "--release"] and cwd == project.resolve()
    assert runner.call_args.kwargs["env"][PREFIX + "key.alias"] == "release"
    assert result.exit_code == 0
    assert "Version 1.0.5 (code 11 -> 12) in pubspec.yaml" in result.stdout
    assert android_version.read(project).code == 12


def test_an_aab_from_another_gradle_folder_bumps_that_folder(project, runner, tmp_path, monkeypatch):
    from app import android_version
    tool = _signed_tool(tmp_path, monkeypatch)
    gradle = project / "mobile"
    (gradle / "app").mkdir(parents=True)
    (gradle / WRAPPER).touch()
    (gradle / "app/build.gradle").write_text("versionCode 30\nversionName '3.0'\n", encoding="utf-8")
    _bundle(gradle / "app/build/outputs/bundle/release/app-release.aab")

    result = tool.run("kind=aab\ndir=mobile", project)

    assert "Version 3.0 (code 30 -> 31) in mobile/app/build.gradle" in result.stdout
    assert android_version.read(project, "mobile").code == 31
    assert android_version.read(project).code == 1          # android/ untouched


def test_a_failed_aab_restores_the_code_even_with_an_unusual_name(project, runner, tmp_path, monkeypatch):
    from app import android_version
    tool = _signed_tool(tmp_path, monkeypatch)
    gradle_file = project / "android/app/build.gradle"
    gradle_file.write_text('versionCode 7\nversionName "1.0+hotfix"\n', encoding="utf-8")
    runner.return_value = _result(exit_code=1, stderr="BUILD FAILED")

    result = tool.run("kind=aab", project)

    assert gradle_file.read_text(encoding="utf-8") == 'versionCode 7\nversionName "1.0+hotfix"\n'
    assert "versionCode put back to 7" in result.stderr
    assert android_version.read(project).code == 7


@pytest.mark.parametrize("summary, said", [
    ("33 actionable tasks: 33 up-to-date", True),
    ("33 actionable tasks: 1 executed, 32 up-to-date", False),
])
def test_a_build_with_nothing_to_do_says_the_file_is_already_current(project, runner, summary, said):
    outputs = project / "android/app/build/outputs/apk/debug"
    outputs.mkdir(parents=True)
    apk = outputs / "app-debug.apk"
    apk.write_bytes(b"x")
    made = datetime(2026, 12, 6, 20, 19).timestamp()        # local time
    os.utime(apk, (made, made))
    runner.return_value = _result(stdout=f"BUILD SUCCESSFUL in 9s\n{summary}\n")

    result = AndroidBuild().run("", project)

    assert result.exit_code == 0
    assert ("Nothing changed since the last build" in result.stdout) is said
    assert ("app-debug.apk is dated 2026-12-06 20:19." in result.stdout) is said


# T1 (Dan 2026-12-10): the hub adds the standard Gradle wrapper itself.

def test_add_wrapper_puts_the_standard_wrapper_where_the_app_is(tmp_path):
    from app.tools.android_build import add_wrapper
    written = add_wrapper(tmp_path, ".", "9.6.0")
    assert written == ["gradle/wrapper/gradle-wrapper.properties", "gradle/wrapper/gradle-wrapper.jar",
                       "gradlew", "gradlew.bat"]                 # the launchers last
    if os.name != "nt":
        assert os.access(tmp_path / "gradlew", os.X_OK)
    props = (tmp_path / "gradle/wrapper/gradle-wrapper.properties").read_text(encoding="utf-8")
    assert "gradle-9.6.0-all.zip" in props and "{version}" not in props
    assert (tmp_path / "gradle/wrapper/gradle-wrapper.jar").stat().st_size > 1000
    assert b"\r\n" in (tmp_path / "gradlew.bat").read_bytes()


def test_add_wrapper_never_writes_over_a_file_or_leaves_the_project(tmp_path):
    from app.tools.android_build import add_wrapper
    (tmp_path / "android").mkdir()
    (tmp_path / "android" / "gradlew").write_text("mine", encoding="utf-8")
    written = add_wrapper(tmp_path, "android", "9.6.0")
    assert "android/gradlew" not in written and len(written) == 3
    assert (tmp_path / "android" / "gradlew").read_text(encoding="utf-8") == "mine"
    for bad in ("..", "missing"):
        with pytest.raises(ParamError):
            add_wrapper(tmp_path, bad, "9.6.0")
    with pytest.raises(ParamError):
        add_wrapper(tmp_path, ".", "9.6.0\ndistributionUrl=http://x")


def test_add_wrapper_never_writes_through_a_linked_folder(tmp_path):
    from app.tools.android_build import add_wrapper
    _winapi = pytest.importorskip("_winapi")
    project, outside = tmp_path / "p", tmp_path / "outside"
    (project / "gradle").mkdir(parents=True)
    outside.mkdir()
    _winapi.CreateJunction(str(outside), str(project / "gradle" / "wrapper"))
    with pytest.raises(ParamError, match="is a link"):
        add_wrapper(project, ".", "9.6.0")
    assert list(outside.iterdir()) == [] and not (project / "gradlew").exists()


def test_a_wrapper_cut_short_is_still_offered_and_finishes(tmp_path):
    from app import launch
    from app.tools.android_build import add_wrapper
    (tmp_path / "app").mkdir()
    (tmp_path / "settings.gradle.kts").write_text('include(":app")\n', encoding="utf-8")
    (tmp_path / "app" / "build.gradle.kts").write_text('plugins { id("com.android.application") }\n',
                                                        encoding="utf-8")
    (tmp_path / launch.WRAPPER).write_text("", encoding="utf-8")       # launcher but no jar
    assert launch.wrapper_problem(tmp_path, ".")
    assert "gradle/wrapper/gradle-wrapper.jar" in add_wrapper(tmp_path, ".", "9.6.0")
    assert launch.wrapper_problem(tmp_path, ".") == ""


def test_a_wrapper_without_its_properties_is_not_ready(tmp_path):
    from app import launch
    (tmp_path / "gradle" / "wrapper").mkdir(parents=True)
    (tmp_path / "gradle" / "wrapper" / "gradle-wrapper.jar").write_bytes(b"jar")
    (tmp_path / launch.WRAPPER).write_text("", encoding="utf-8")
    assert launch.wrapper_problem(tmp_path, ".")


def test_add_wrapper_leaves_no_staged_files(tmp_path):
    from app.tools.android_build import add_wrapper
    add_wrapper(tmp_path, ".", "9.6.0")
    assert not [p for p in tmp_path.rglob("*.part")]


@pytest.mark.parametrize("files, wanted", [
    ({"gradle/libs.versions.toml": '[versions]\nagp = "9.5.3"\n'}, "9.6.0"),
    ({"gradle/libs.versions.toml": '[versions]\nagp = "8.7.3"\n'}, "8.14.3"),
    ({"build.gradle": "plugins {\n    id 'com.android.application' version '8.7.3' apply false\n}\n"}, "8.14.3"),
    ({"build.gradle.kts": 'plugins {\n    id("com.android.application") version "8.2.0" apply false\n}\n'}, "8.14.3"),
    ({}, "9.6.0"),
])
def test_the_gradle_version_suits_the_android_plugin(tmp_path, files, wanted):
    from app.tools.android_build import gradle_for
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    assert gradle_for(tmp_path) == wanted
