"""An Android app's version (versionName and versionCode) in its own files:
`pubspec.yaml` for a Flutter app, else `<gradle_dir>/app/build.gradle(.kts)`.
Edits replace only the value text."""

import re
from dataclasses import dataclass, replace
from pathlib import Path


_MAX_CODE = 2_100_000_000
_FLUTTER_VERSION = re.compile(
    r"""^\ufeff?version:[ \t]+(?P<quote>['"]?)(?P<name>[^'"+#\r\n]+)"""
    r"""\+(?P<code>[0-9]+)(?P=quote)[ \t]*(?:\#[^\r\n]*)?\r?$""",
    re.MULTILINE,
)
_FLUTTER_SECTION = re.compile(r"^﻿?flutter:", re.MULTILINE)
# A name Dan sets: safe as a YAML plain scalar and inside Groovy/Kotlin
# double quotes (no $ interpolation, quotes, # or backslashes).
_SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._()\-]*")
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


def _find(folder: Path, gradle_dir: str = "android") -> _Match | None:
    file = "pubspec.yaml"
    # pubspec.yaml counts only for a Flutter app (a flutter: section) built
    # from the default folder; a Gradle app elsewhere uses its own file.
    text = _read_text(folder, file) if gradle_dir.strip("/\\") in ("", "android") else ""
    flutter = _FLUTTER_VERSION.search(text) if _FLUTTER_SECTION.search(text) else None
    if flutter and flutter["name"].strip():
        version = Version(int(flutter["code"]), flutter["name"], "flutter", file)
        return _Match(version, text, flutter.span("code"), flutter.span("name"))

    base = gradle_dir.replace("\\", "/").strip("/") or "android"
    prefix = "" if base == "." else f"{base}/"      # "." : a Gradle project at the top
    for file in (f"{prefix}app/build.gradle", f"{prefix}app/build.gradle.kts"):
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


def read(folder: Path, gradle_dir: str = "android") -> Version | None:
    match = _find(folder, gradle_dir)
    return match.version if match else None


def _require_match(folder: Path, gradle_dir: str = "android") -> _Match:
    match = _find(folder, gradle_dir)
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


def write(folder: Path, code: int, name: str, gradle_dir: str = "android") -> Version:
    _validate_code(code)
    if not isinstance(name, str) or not name.strip() or len(name) > 100:
        raise VersionError("Version name must contain 1 to 100 characters and cannot be blank.")
    if not _SAFE_NAME.fullmatch(name.strip()):
        raise VersionError("Version name may only use letters, digits, spaces and . - _ ( ), "
                           "starting with a letter or digit (e.g. 1.2.0 or 2.0-beta).")
    name = name.strip()
    match = _require_match(folder, gradle_dir)
    if match.version.kind == "flutter" and match.text[match.name_span[0] - 1] not in "'\"":
        name = name.lstrip(" \t")
    return _save(folder, match, code, name)


def bump(folder: Path, gradle_dir: str = "android") -> tuple[Version, Version]:
    match = _require_match(folder, gradle_dir)
    code = match.version.code + 1
    _validate_code(code)
    return match.version, _save(folder, match, code)


def restore_code(folder: Path, code: int, gradle_dir: str = "android") -> Version:
    """Put versionCode back after a failed build: only the code is written
    and the name is left alone (it may be one write() would refuse)."""
    if isinstance(code, bool) or not isinstance(code, int) or not 0 <= code <= _MAX_CODE:
        raise VersionError("Version code must be a whole number from 0 to 2,100,000,000.")
    return _save(folder, _require_match(folder, gradle_dir), code)
