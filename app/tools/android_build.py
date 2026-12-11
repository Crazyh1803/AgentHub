"""Build Android with the project's Gradle wrapper, or with Flutter for a
Flutter app (pubspec.yaml at the top).

Use kind=debug for an APK (the default) or kind=aab for a signed release
bundle. Use dir= to choose the Gradle folder inside the project (default
android; Gradle apps only). Release signing is set up in
config/android_signing.local.yaml. A signed AAB first adds 1 to the app's
versionCode (app/android_version.py) and puts it back if the build fails.
"""

import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import yaml

from app.adapters.base import RunResult, make_result, run_command
from app.settings import ROOT
from app.tools.base import EXIT_BAD_INPUT, ParamError, Tool, parse_params

try:                    # optional: without it, builds just don't touch the version
    from app import android_version
except ImportError:     # pragma: no cover
    android_version = None

BUILDS = {             # kind: (Gradle task, output under app/build/outputs/)
    "debug": ("assembleDebug", "apk/debug/*.apk"),
    "aab": ("bundleRelease", "bundle/release/*.aab"),
}
FLUTTER_BUILDS = {     # kind: (flutter arguments, output under build/app/outputs/)
    "debug": (["build", "apk", "--debug"], "flutter-apk/app-debug.apk"),
    "aab": (["build", "appbundle", "--release"], "bundle/release/*.aab"),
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
SYMLINK_HINT_TEXT = "requires symlink support"      # what flutter prints
SYMLINK_HINT = ("Flutter needs Windows Developer Mode to build apps with plugins: "
                "Settings > System > For developers > Developer Mode, then build again.")


# T1 (Dan 2026-12-10): a Gradle project made without its wrapper gets the standard
# one from here, free, with no agent. The version is android_build's gradle_version.
WRAPPER_TEMPLATE = Path(__file__).parent / "templates" / "gradle-wrapper"
WRAPPER_PROPERTIES = "gradle/wrapper/gradle-wrapper.properties"
GRADLE_VERSION = "9.6.0"          # for Android Gradle plugin 9
GRADLE_FOR_AGP8 = "8.14.3"        # Gradle 9.6 breaks some plugin 8.x builds
_AGP = re.compile(r"""^\s*agp\s*=\s*["'](\d+)\.|com\.android\.application["']\)?\s+version\s+["'](\d+)\.""", re.M)


def gradle_for(base: Path, default: str = GRADLE_VERSION) -> str:
    """The Gradle version for the Android plugin the project at base declares
    (version catalog `agp = "x"` or `id 'com.android.application' version 'x'`):
    plugin 8 or older gets GRADLE_FOR_AGP8, else `default`."""
    for rel in ("gradle/libs.versions.toml", "build.gradle", "build.gradle.kts",
                "settings.gradle", "settings.gradle.kts"):
        try:
            found = _AGP.search((base / rel).read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if found:
            return GRADLE_FOR_AGP8 if int(found.group(1) or found.group(2)) < 9 else default
    return default
_GRADLE_VERSION = re.compile(r"\d+\.\d+(\.\d+)?(-rc-\d+)?")


def add_wrapper(project: Path, gradle_dir: str, version: str = GRADLE_VERSION) -> list[str]:
    """Put the standard Gradle wrapper in project/gradle_dir ("android" or "."),
    for Gradle `version`. Never writes over a file, never through a link
    (symlink or junction), never outside the project. The launchers go last,
    so a wrapper cut short has no launcher and the menu still offers it.
    Returns the paths written, relative to the project."""
    if not _GRADLE_VERSION.fullmatch(version):
        raise ParamError(f"gradle_version {version!r} is not a Gradle version like 9.6.0")
    root = project.resolve()
    base = project / gradle_dir
    if ".." in Path(gradle_dir).parts or not base.resolve().is_relative_to(root) or not base.is_dir():
        raise ParamError(f"dir={gradle_dir} must be a folder inside the project")
    written = []
    for rel in (WRAPPER_PROPERTIES, "gradle/wrapper/gradle-wrapper.jar", "gradlew", "gradlew.bat"):
        target = base / rel
        for step in [base, *(base / part for part in _prefixes(rel))]:
            if _linked(step):
                raise ParamError(f"{step.relative_to(project).as_posix()} is a link; not added")
        if target.is_file():
            continue                          # a file of the project's own: kept
        target.parent.mkdir(parents=True, exist_ok=True)
        if _linked(target.parent):
            raise ParamError(f"{target.parent.relative_to(project).as_posix()} is a link; not added")
        if rel == WRAPPER_PROPERTIES:
            data = (WRAPPER_TEMPLATE / (rel + ".template")).read_text(encoding="utf-8")
            data = data.replace("{version}", version).encode("utf-8")
        else:
            data = (WRAPPER_TEMPLATE / rel).read_bytes()
        # Staged under a unique name, then linked in: a cut-short copy never
        # sits at the real name, and the link never replaces a file.
        fd, staged = tempfile.mkstemp(dir=target.parent, prefix=".hub-", suffix=".part")
        try:
            with os.fdopen(fd, "wb") as out:
                out.write(data)
            if rel == "gradlew":
                os.chmod(staged, 0o755)       # run directly off Windows
            os.link(staged, target)
        except FileExistsError:
            raise ParamError(f"{target.relative_to(project).as_posix()} is in the way; not added") from None
        finally:
            Path(staged).unlink(missing_ok=True)
        written.append(target.relative_to(root).as_posix())
    return written


def _prefixes(rel: str) -> list[str]:
    """Every path on the way to rel: "a/b/c" -> ["a", "a/b", "a/b/c"]."""
    parts = rel.split("/")
    return ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]


def _linked(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


class AndroidBuild(Tool):
    name = "android_build"
    executable = "gradlew"

    def __init__(self):
        self.sdk_env: dict[str, str] = {}
        self.signing_file = ROOT / SIGNING_FILE
        self.flutter = "flutter"        # the entry's flutter: path, else on PATH
        self.gradle_version = GRADLE_VERSION     # for a wrapper the hub adds (T1)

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
        version = entry.get("gradle_version")
        self.gradle_version = (version.strip() if isinstance(version, str) and version.strip()
                               else GRADLE_VERSION)
        flutter = entry.get("flutter")
        self.flutter = (str(Path(flutter.strip()).expanduser())
                        if isinstance(flutter, str) and flutter.strip() else "flutter")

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
        build = self._plan(parse_params(text), workdir)
        if build.kind == "aab":
            self._read_signing(workdir.resolve().name)
        return subprocess.list2cmdline([build.program, *build.args])

    def run(self, text: str, workdir: Path) -> RunResult:
        started = datetime.now(timezone.utc)
        env = self.sdk_env.copy()
        signing = {}
        try:
            build = self._plan(parse_params(text), workdir)
            if build.kind == "aab":
                signing = self._read_signing(workdir.resolve().name)
                if not signing["key.alias"]:
                    signing["key.alias"] = self._discover_alias(signing, build.cwd)
                env.update({SIGNING_PREFIX + key: value for key, value in signing.items()})
            versions = _versions(build.kind, workdir, build.gradle_dir)   # bumps for an AAB: last, after every check
        except ParamError as exc:
            result = make_result(self.name, started, EXIT_BAD_INPUT, "", _redact(str(exc), signing))
            result.command = f"{self.executable} (not run: bad input)"
            return result

        result = run_command(
            self.name, build.program, build.args, build.cwd, self.run_timeout_s, env=env or None,
        )
        result.command = subprocess.list2cmdline([build.program, *build.args])
        if result.exit_code == 0:
            artifact = _newest(build.outputs, build.pattern)
            notes = [_artifact_note(artifact, build.outputs / build.pattern, workdir.resolve()),
                     _unchanged_note(result.stdout, artifact)]
            if signing and artifact is not None:
                # Gradle can finish without signing (e.g. a POSIX gradlew drops
                # the dotted ORG_GRADLE_PROJECT_ names): check the bundle itself.
                if _is_signed(artifact):
                    notes.append(f"Signed with alias {signing['key.alias']}")
                else:
                    result.exit_code = 1
                    result.stderr = "\n".join(filter(None, [
                        result.stderr.rstrip(), "The bundle is not signed: Gradle did not get the signing settings."]))
            if signing and artifact is None:
                result.exit_code = 1        # nothing to upload: don't keep the new versionCode
            if result.exit_code == 0:
                notes.append(_version_note(versions))
            result.stdout = "\n".join(filter(None, [result.stdout.rstrip(), *notes]))
        if result.exit_code != 0 and SYMLINK_HINT_TEXT in result.stdout + result.stderr:
            result.stderr = "\n".join(filter(None, [result.stderr.rstrip(), SYMLINK_HINT]))
        if result.exit_code != 0 and versions and versions[0] != versions[1]:
            # Put the code back first, then say what actually happened.
            old = versions[0]
            try:
                _put_back(workdir, versions, build.gradle_dir)
                note = f"versionCode put back to {old.code} in {old.file}: the build did not make a signed bundle"
            except (OSError, ValueError) as exc:     # VersionError is a ValueError
                note = (f"Could not put versionCode back to {old.code} in {old.file}: {exc}. "
                        "Set it with Set version in the Play menu.")
            result.stderr = "\n".join(filter(None, [result.stderr.rstrip(), note]))
        result.stdout = _redact(result.stdout, signing)
        result.stderr = _redact(result.stderr, signing)
        return result

    def _plan(self, params: dict[str, str], workdir: Path) -> "Build":
        """What to run: Flutter for a Flutter app, else the Gradle wrapper."""
        if is_flutter(workdir):
            return self._flutter_plan(params, workdir)
        kind, wrapper, args = _build(params, workdir)
        outputs = wrapper.parent / "app" / "build" / "outputs"
        gradle_dir = wrapper.parent.relative_to(workdir.resolve()).as_posix()
        return Build(kind, str(wrapper), args, wrapper.parent, outputs, BUILDS[kind][1], gradle_dir)

    def _flutter_plan(self, params: dict[str, str], workdir: Path) -> "Build":
        unknown = params.keys() - {"kind", "dir"}
        if unknown:
            raise ParamError(f"Unknown parameter {', '.join(sorted(unknown))}: use kind")
        kind = params.get("kind", "debug")
        if kind not in FLUTTER_BUILDS:
            raise ParamError("kind must be debug or aab")
        if params.get("dir", "android").strip("/\\") != "android":
            raise ParamError("dir= is for Gradle apps; a Flutter app builds from the project folder")
        program = shutil.which(self.flutter)
        if program is None:
            raise ParamError(f"Flutter was not found ({self.flutter}): set flutter: in the tool's "
                             "capabilities.yaml entry or put flutter on PATH")
        project = workdir.resolve()
        args, pattern = FLUTTER_BUILDS[kind]
        return Build(kind, program, list(args), project, project / "build" / "app" / "outputs", pattern)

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


@dataclass(frozen=True)
class Build:
    kind: str           # debug or aab
    program: str        # full path: the Gradle wrapper or flutter
    args: list[str]
    cwd: Path
    outputs: Path       # where the build writes its APK or AAB
    pattern: str        # glob under outputs
    gradle_dir: str = "android"     # where the Gradle app's version file is (Flutter: pubspec.yaml)


def is_flutter(folder: Path) -> bool:
    """True for a Flutter app: pubspec.yaml with a flutter: section, and android/."""
    try:
        pubspec = (folder / "pubspec.yaml").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return False
    return (folder / "android").is_dir() and re.search(r"^flutter:", pubspec, re.M) is not None


def _versions(kind: str, workdir: Path, gradle_dir: str) -> tuple | None:
    """(old, new) after adding 1 to versionCode for an AAB; (version, version)
    for a debug APK; None when the version module is gone or (debug) there
    is no version. An AAB with no version to bump is refused."""
    if android_version is None:
        return None
    if kind == "aab":
        try:
            return android_version.bump(workdir, gradle_dir)
        except android_version.VersionError as exc:
            raise ParamError(f"Can't add 1 to versionCode: {exc}") from None
    try:
        current = android_version.read(workdir, gradle_dir)
    except android_version.VersionError:
        return None             # a debug APK only reports the version
    return (current, current) if current is not None else None


def _version_note(versions: tuple | None) -> str:
    """The version line of a successful build."""
    if not versions:
        return ""
    old, new = versions
    if old == new:
        return f"Version {new.name} (code {new.code}) in {new.file}"
    return f"Version {new.name} (code {old.code} -> {new.code}) in {new.file}"


def _put_back(workdir: Path, versions: tuple, gradle_dir: str) -> None:
    """Write the old versionCode back (only the code: the name stays)."""
    old, new = versions
    if old != new and android_version is not None:
        android_version.restore_code(workdir, old.code, gradle_dir)


def _newest(outputs: Path, pattern: str) -> Path | None:
    """The newest APK or AAB the build wrote, or None."""
    try:
        return max(
            (path for path in outputs.glob(pattern) if path.is_file()),
            key=lambda path: path.stat().st_mtime_ns, default=None,
        )
    except OSError:
        return None


def _artifact_note(artifact: Path | None, expected: Path, project: Path) -> str:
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
    try:
        shown = expected.relative_to(project).as_posix()
    except ValueError:
        shown = expected.as_posix()
    return f"No build artifact found in {shown}"


def _unchanged_note(stdout: str, artifact: Path | None) -> str:
    """Gradle ran no task ("33 actionable tasks: 33 up-to-date"): nothing the
    build reads changed and it wrote no file. Said, so an old file date
    doesn't look like a failed build."""
    match = re.search(r"^(\d+) actionable tasks?: (\d+) up-to-date\s*$", stdout, re.M)
    if artifact is None or match is None or match[1] != match[2]:
        return ""
    try:
        made = datetime.fromtimestamp(artifact.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
    except OSError:
        return ""
    return (f"Nothing changed since the last build: Gradle found every task up to date and made "
            f"no new file. {artifact.name} is dated {made}.")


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
