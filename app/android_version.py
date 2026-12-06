import re
from dataclasses import dataclass, replace
from pathlib import Path


_MAX_CODE = 2_100_000_000
_FLUTTER_VERSION = re.compile(
    r"""^\ufeff?version:[ \t]+(?P<quote>['"]?)(?P<name>[^'"+#\r\n]+)"""
    r"""\+(?P<code>[0-9]+)(?P=quote)[ \t]*(?:\#[^\r\n]*)?\r?$""",
    re.MULTILINE,
)
_GRADLE_FIELD = re.compile(
    r"^\ufeff?[ \t]*(?P<key>versionCode|versionName)\b(?P<value>[^\r\n]*)",
    re.MULTILINE,
)
_GRADLE_PREFIX = r"(?:[ \t]*=[ \t]*|[ \t]+)"
_GRADLE_SUFFIX = r"[ \t]*;?[ \t]*(?://[^\r\n]*)?"
_GRADLE_CODE = re.compile(_GRADLE_PREFIX + r"(?P<code>[0-9]+)" + _GRADLE_SUFFIX)
_GRADLE_NAME = re.compile(
    _GRADLE_PREFIX + r"""(?P<quote>['"])(?P<name>.*?)(?P=quote)""" + _GRADLE_SUFFIX
)


@dataclass(frozen=True)
class Version:
    code: int
    name: str
    kind: str
    file: str


class VersionError(ValueError):
    pass


@dataclass(frozen=True)
class _Match:
    version: Version
    text: str
    code_span: tuple[int, int]
    name_span: tuple[int, int]


def _read_text(folder: Path, file: str) -> str:
    try:
        return (folder / file).read_bytes().decode("utf-8", errors="surrogateescape")
    except FileNotFoundError:
        return ""
    except OSError as exc:
        raise VersionError(f"Could not read the Android version from {file}: {exc}") from exc


def _find(folder: Path) -> _Match | None:
    file = "pubspec.yaml"
    text = _read_text(folder, file)
    flutter = _FLUTTER_VERSION.search(text)
    if flutter and flutter["name"].strip():
        version = Version(int(flutter["code"]), flutter["name"], "flutter", file)
        return _Match(version, text, flutter.span("code"), flutter.span("name"))

    for file in ("android/app/build.gradle", "android/app/build.gradle.kts"):
        text = _read_text(folder, file)
        fields = {}
        for field in _GRADLE_FIELD.finditer(text):
            fields.setdefault(field["key"], field.span("value"))
            if len(fields) == 2:
                break
        if len(fields) < 2:
            continue
        code = _GRADLE_CODE.fullmatch(text, *fields["versionCode"])
        name = _GRADLE_NAME.fullmatch(text, *fields["versionName"])
        if code and name and name["quote"] not in name["name"]:
            version = Version(int(code["code"]), name["name"], "gradle", file)
            return _Match(version, text, code.span("code"), name.span("name"))
    return None


def read(folder: Path) -> Version | None:
    match = _find(folder)
    return match.version if match else None


def _require_match(folder: Path) -> _Match:
    match = _find(folder)
    if match is None:
        raise VersionError(f"No Android version found in {folder}.")
    return match


def _validate_code(code: int) -> None:
    if isinstance(code, bool) or not isinstance(code, int) or not 1 <= code <= _MAX_CODE:
        raise VersionError("Version code must be a whole number from 1 to 2,100,000,000.")


def _save(folder: Path, match: _Match, code: int, name: str | None = None) -> Version:
    edits = [(match.code_span, str(code))]
    if name is not None:
        edits.append((match.name_span, name))
    text = match.text
    for (start, end), value in sorted(edits, reverse=True):
        text = text[:start] + value + text[end:]
    file = match.version.file
    try:
        (folder / file).write_bytes(text.encode("utf-8", errors="surrogateescape"))
    except (OSError, UnicodeError) as exc:
        raise VersionError(f"Could not write the Android version to {file}: {exc}") from exc
    return replace(match.version, code=code, name=match.version.name if name is None else name)


def write(folder: Path, code: int, name: str) -> Version:
    _validate_code(code)
    if not isinstance(name, str) or not name.strip() or len(name) > 100:
        raise VersionError("Version name must contain 1 to 100 characters and cannot be blank.")
    if any(char in name for char in "'\"+\n\r#"):
        raise VersionError("Version name cannot contain quotes, plus signs, line breaks, or #.")
    match = _require_match(folder)
    if match.version.kind == "flutter" and match.text[match.name_span[0] - 1] not in "'\"":
        name = name.lstrip(" \t")
    return _save(folder, match, code, name)


def bump(folder: Path) -> tuple[Version, Version]:
    match = _require_match(folder)
    code = match.version.code + 1
    _validate_code(code)
    return match.version, _save(folder, match, code)
