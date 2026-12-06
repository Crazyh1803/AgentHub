"""Build Android with the project's Gradle wrapper.

Use kind=debug for an APK (the default) or kind=aab for a signed release
bundle. Use dir= to choose the Gradle folder inside the project (default
android). Release signing is set up in config/android_signing.local.yaml.
"""

import os
import re
import shutil
import subprocess
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import yaml

from app.adapters.base import RunResult, make_result, run_command
from app.settings import ROOT
from app.tools.base import EXIT_BAD_INPUT, ParamError, Tool, parse_params

BUILDS = {
    "debug": ("assembleDebug", "apk/debug/*.apk"),
    "aab": ("bundleRelease", "bundle/release/*.aab"),
}
SIGNING_FILE = "config/android_signing.local.yaml"
SIGNING_PREFIX = "ORG_GRADLE_PROJECT_android.injected.signing."
KEYTOOL_PASSWORD = "AGENT_HUB_KEYTOOL_STOREPASS"
# gradlew.bat keeps the dotted ORG_GRADLE_PROJECT_ names; a POSIX gradlew
# (sh) drops them, so the bundle would come out unsigned.
SIGNING_WORKS = os.name == "nt"
NO_KEYTOOL = ("No keytool found: set java_home to a JDK in config/capabilities.yaml "
              "or set alias in the signing file")
SIGNATURE_BLOCKS = (".RSA", ".EC", ".DSA")


class AndroidBuild(Tool):
    name = "android_build"
    executable = "gradlew"

    def __init__(self):
        self.sdk_env: dict[str, str] = {}
        self.signing_file = ROOT / SIGNING_FILE

    def configure(self, entry: dict) -> None:
        self.sdk_env = {
            key.upper(): str(Path(value.strip()).expanduser())
            for key in ("java_home", "android_home")
            if isinstance(value := entry.get(key), str) and value.strip()
        }
        # A configured JDK that isn't there is ignored, so available() and
        # run() agree: both fall back to the inherited JAVA_HOME or PATH.
        java = Path(self.sdk_env.get("JAVA_HOME", "")) / "bin" / _exe("java")
        if "JAVA_HOME" in self.sdk_env and not java.is_file():
            del self.sdk_env["JAVA_HOME"]
        if "ANDROID_HOME" in self.sdk_env and not Path(self.sdk_env["ANDROID_HOME"]).is_dir():
            del self.sdk_env["ANDROID_HOME"]
        chosen = entry.get("signing_file")
        chosen = chosen.strip() if isinstance(chosen, str) and chosen.strip() else SIGNING_FILE
        self.signing_file = ROOT / Path(chosen).expanduser()

    def available(self) -> bool:
        return self._find_java_program("java") is not None

    def signing_problem(self, workdir: Path) -> str:
        """Why a signed AAB can't be built for this project yet ("" if it can),
        for the Play menu. Reads the signing file; never shows a password."""
        try:
            signing = self._read_signing(workdir.resolve().name)
        except ParamError as exc:
            return str(exc)
        if not signing["key.alias"] and self._find_java_program("keytool") is None:
            return NO_KEYTOOL
        return ""

    def command_line(self, text: str, workdir: Path) -> str:
        kind, wrapper, args = _build(parse_params(text), workdir)
        if kind == "aab":
            self._read_signing(workdir.resolve().name)
        return subprocess.list2cmdline([str(wrapper), *args])

    def run(self, text: str, workdir: Path) -> RunResult:
        started = datetime.now(timezone.utc)
        env = self.sdk_env.copy()
        signing = {}
        try:
            kind, wrapper, args = _build(parse_params(text), workdir)
            if kind == "aab":
                signing = self._read_signing(workdir.resolve().name)
                if not signing["key.alias"]:
                    signing["key.alias"] = self._discover_alias(signing, wrapper.parent)
                env.update({SIGNING_PREFIX + key: value for key, value in signing.items()})
        except ParamError as exc:
            result = make_result(self.name, started, EXIT_BAD_INPUT, "", _redact(str(exc), signing))
            result.command = f"{self.executable} (not run: bad input)"
            return result

        result = run_command(
            self.name, str(wrapper), args, wrapper.parent, self.run_timeout_s, env=env or None,
        )
        result.command = subprocess.list2cmdline([str(wrapper), *args])
        if result.exit_code == 0:
            artifact = _artifact(kind, wrapper.parent)
            notes = [_artifact_note(kind, artifact, wrapper.parent, workdir.resolve())]
            if signing and artifact is not None:
                # Gradle can finish without signing (e.g. a POSIX gradlew drops
                # the dotted ORG_GRADLE_PROJECT_ names): check the bundle itself.
                if _is_signed(artifact):
                    notes.append(f"Signed with alias {signing['key.alias']}")
                else:
                    result.exit_code = 1
                    result.stderr = "\n".join(filter(None, [
                        result.stderr.rstrip(), "The bundle is not signed: Gradle did not get the signing settings."]))
            result.stdout = "\n".join(filter(None, [result.stdout.rstrip(), *notes]))
        result.stdout = _redact(result.stdout, signing)
        result.stderr = _redact(result.stderr, signing)
        return result

    def _find_java_program(self, name: str) -> str | None:
        filename = _exe(name)
        for home in (self.sdk_env.get("JAVA_HOME"), os.environ.get("JAVA_HOME")):
            if home and (found := shutil.which(str(Path(home) / "bin" / filename))):
                return found
        return shutil.which(name)

    def _read_signing(self, project: str) -> dict[str, str]:
        if not SIGNING_WORKS:
            raise ParamError("Signed AABs are built on Windows only: a POSIX gradlew drops the signing settings")
        path = self.signing_file
        try:
            config = yaml.safe_load(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise ParamError(
                f"No Android signing file at {path}: copy config/android_signing.example.yaml and fill it in"
            ) from None
        except (OSError, UnicodeError, ValueError, yaml.YAMLError):   # ValueError: e.g. a bad date
            raise ParamError(f"Could not read Android signing settings in {path}: check the file and its YAML") from None

        error = f"Check the default and projects mappings in {path}"
        config = _mapping(config, error)
        defaults = _mapping(config.get("default"), error)
        projects = _mapping(config.get("projects"), error)
        overrides = _mapping(projects.get(project), error)
        # A project's setting counts unless it is missing or blank; a
        # non-string (store_password: 0) is kept so _signing_value refuses it.
        settings = {**defaults, **{key: value for key, value in overrides.items()
                                   if value is not None and not (isinstance(value, str) and not value.strip())}}

        keystore = _signing_value(settings, "keystore", path).strip()
        if not keystore:
            raise ParamError(f"No Android keystore set: set keystore in {path}")
        try:        # an unready drive or a bad path raises rather than saying False
            file = (ROOT / Path(keystore).expanduser()).resolve()
            found = file.is_file()
        except (OSError, RuntimeError, ValueError):
            found = False
        if not found:
            raise ParamError(
                f"Android keystore file is missing: check keystore in {path} "
                "and make sure its drive is mounted (for example, Google Drive G:)"
            )
        store_password = _signing_value(settings, "store_password", path)
        if not store_password:
            raise ParamError(f"No Android store password: set store_password in {path}")
        return {
            "store.file": str(file),
            "store.password": store_password,
            "key.alias": _signing_value(settings, "alias", path).strip(),
            "key.password": _signing_value(settings, "key_password", path) or store_password,
        }

    def _discover_alias(self, signing: dict[str, str], folder: Path) -> str:
        keytool = self._find_java_program("keytool")
        if keytool is None:
            raise ParamError(NO_KEYTOOL)
        aliases = _private_key_aliases(keytool, signing["store.file"], signing["store.password"], folder)
        if len(aliases) != 1:
            found = ", ".join(aliases) or "none"
            raise ParamError(f"PrivateKeyEntry aliases found: {found}. Set alias in {self.signing_file}")
        return aliases[0]


def _build(params: dict[str, str], workdir: Path) -> tuple[str, Path, list[str]]:
    unknown = params.keys() - {"kind", "dir"}
    if unknown:
        raise ParamError(f"Unknown parameter {', '.join(sorted(unknown))}: use kind or dir")
    kind = params.get("kind", "debug")
    if kind not in BUILDS:
        raise ParamError("kind must be debug or aab")

    chosen = Path(params.get("dir") or "android")
    project = workdir.resolve()
    try:
        folder = (project / chosen).resolve()
    except (OSError, RuntimeError, ValueError):
        raise ParamError(f"dir={chosen} must be a folder inside the project") from None
    if ".." in chosen.parts or not folder.is_relative_to(project):
        raise ParamError(f"dir={chosen} must be a folder inside the project")
    wrapper = folder / ("gradlew.bat" if os.name == "nt" else "gradlew")
    if not wrapper.is_file():
        raise ParamError(f"No Gradle wrapper in {chosen.as_posix().rstrip('/')}/ (expected {wrapper.name})")
    if not wrapper.resolve().is_relative_to(project):
        raise ParamError("The Gradle wrapper must be inside the project")
    return kind, wrapper, [BUILDS[kind][0], "--console", "plain", "--no-daemon"]


def _mapping(value, error: str) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ParamError(error)
    return value


def _signing_value(settings: dict, key: str, path: Path) -> str:
    value = settings.get(key)
    if value is None:
        return ""
    if not isinstance(value, str) or "\0" in value:
        raise ParamError(f"Set {key} as a quoted string in {path}")
    return value


def _private_key_aliases(keytool: str, file: str, password: str, folder: Path) -> list[str]:
    result = run_command(
        "android_build", keytool,
        ["-J-Duser.language=en", "-J-Duser.country=US", "-list",
         "-keystore", file, "-storepass:env", KEYTOOL_PASSWORD],
        folder, 30, env={KEYTOOL_PASSWORD: password},
    )
    if result.exit_code != 0:
        raise ParamError(
            "Keytool could not list the keystore: check keystore and store_password in the signing file"
        )
    # The US locale uses e.g. Dec 6, 2026. The alias itself may contain commas.
    return re.findall(r"^(.+), [A-Za-z]{3} \d{1,2}, \d{4}, PrivateKeyEntry(?:,|$)", result.stdout, re.M)


def _artifact(kind: str, folder: Path) -> Path | None:
    """The newest APK or AAB the build wrote, or None."""
    outputs = folder / "app" / "build" / "outputs"
    try:
        return max(
            (path for path in outputs.glob(BUILDS[kind][1]) if path.is_file()),
            key=lambda path: path.stat().st_mtime_ns, default=None,
        )
    except OSError:
        return None


def _artifact_note(kind: str, artifact: Path | None, folder: Path, project: Path) -> str:
    if artifact is not None:
        try:
            size = artifact.stat().st_size / 1_000_000
            try:
                shown = artifact.resolve().relative_to(project).as_posix()
            except ValueError:          # app/build links outside the project
                shown = artifact.as_posix()
            return f"Built: {shown} ({size:.2f} MB)"
        except OSError:
            pass
    pattern = folder / "app" / "build" / "outputs" / BUILDS[kind][1]
    return f"No build artifact found in {pattern.relative_to(project).as_posix()}"


def _is_signed(bundle: Path) -> bool:
    """True if the AAB holds a JAR signature block (META-INF/*.RSA, .EC or .DSA)."""
    try:
        with zipfile.ZipFile(bundle) as archive:
            return any(name.upper().startswith("META-INF/") and name.upper().endswith(SIGNATURE_BLOCKS)
                       for name in archive.namelist())
    except (OSError, zipfile.BadZipFile):
        return False


def _exe(name: str) -> str:
    return f"{name}.exe" if os.name == "nt" else name


def _redact(text: str, signing: dict[str, str]) -> str:
    passwords = {signing[key] for key in ("store.password", "key.password") if signing.get(key)}
    passwords |= {value.replace("\r\n", "\n").replace("\r", "\n") for value in passwords}
    if not passwords:
        return text
    pattern = "|".join(re.escape(value) for value in sorted(passwords, key=len, reverse=True))
    return re.sub(pattern, "[redacted]", text)
