import pytest

from app.android_version import Version, VersionError, bump, read, write


@pytest.mark.parametrize("quote", [b"", b"'", b'"'])
def test_flutter_read_write_and_bump(tmp_path, quote):
    pubspec = tmp_path / "pubspec.yaml"
    prefix = b"example:\r\n  version: 9.9+99\r\nversion:  " + quote
    suffix = quote + b"  # Android release\r\ndescription: Caf\xc3\xa9\r\n"
    pubspec.write_bytes(prefix + b"1.0.0+7" + suffix)

    assert read(tmp_path) == Version(7, "1.0.0", "flutter", "pubspec.yaml")
    written = write(tmp_path, 99, "2.0.0-beta")
    assert written == Version(99, "2.0.0-beta", "flutter", "pubspec.yaml")
    assert pubspec.read_bytes() == prefix + b"2.0.0-beta+99" + suffix

    old, new = bump(tmp_path)
    assert old == written
    assert new == Version(100, "2.0.0-beta", "flutter", "pubspec.yaml")
    assert read(tmp_path) == new
    assert pubspec.read_bytes() == prefix + b"2.0.0-beta+100" + suffix


def _gradle_file(tmp_path, filename, content):
    path = tmp_path / "android" / "app" / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


@pytest.mark.parametrize(
    ("filename", "code_line", "name_line"),
    [
        ("build.gradle", b"versionCode  7", b"versionName '1.0'"),
        ("build.gradle.kts", b"versionCode = 7", b'versionName="1.0"'),
    ],
)
def test_gradle_read_write_and_bump(tmp_path, filename, code_line, name_line):
    content = (
        b"android {\r\n"
        b"    // versionCode = 123\r\n"
        b"    // versionName = \"commented out\"\r\n"
        b"    " + name_line + b" // preserve this\r\n"
        b"    " + code_line + b"; // preserve this too\r\n"
        b"    productFlavors {\r\n"
        b"        versionCode = 42\r\n"
        b"        versionName = \"flavor\"\r\n"
        b"    }\r\n"
        b"}\r\n"
    )
    path = _gradle_file(tmp_path, filename, content)
    relative = f"android/app/{filename}"

    assert read(tmp_path) == Version(7, "1.0", "gradle", relative)
    written = write(tmp_path, 19, "2.0")
    expected = content.replace(name_line, name_line.replace(b"1.0", b"2.0"))
    expected = expected.replace(code_line, code_line.replace(b"7", b"19"))
    assert written == Version(19, "2.0", "gradle", relative)
    assert path.read_bytes() == expected

    old, new = bump(tmp_path)
    assert old == written
    assert new == Version(20, "2.0", "gradle", relative)
    assert read(tmp_path) == new
    assert path.read_bytes() == expected.replace(
        code_line.replace(b"7", b"19"), code_line.replace(b"7", b"20")
    )


def test_flutter_wins_over_gradle(tmp_path):
    pubspec = tmp_path / "pubspec.yaml"
    pubspec.write_bytes(b"version: 3.0+3\n")
    gradle_content = b"versionCode 7\nversionName '1.0'\n"
    gradle = _gradle_file(tmp_path, "build.gradle", gradle_content)

    assert read(tmp_path) == Version(3, "3.0", "flutter", "pubspec.yaml")
    assert write(tmp_path, 4, "4.0") == Version(4, "4.0", "flutter", "pubspec.yaml")
    assert pubspec.read_bytes() == b"version: 4.0+4\n"
    assert gradle.read_bytes() == gradle_content


def test_quoted_name_preserves_spaces(tmp_path):
    pubspec = tmp_path / "pubspec.yaml"
    pubspec.write_bytes(b'version: "1.0+7"')

    written = write(tmp_path, 8, " 2.0 ")
    assert written.name == " 2.0 "
    assert read(tmp_path) == written
    assert bump(tmp_path)[1].name == " 2.0 "
    assert pubspec.read_bytes() == b'version: " 2.0 +9"'


@pytest.mark.parametrize(
    "content",
    [
        b'versionCode = flutter.versionCode\nversionName = "1.0"\n',
        b'versionCode = flutter.versionCode\nversionCode = 23\nversionName = "1.0"\n',
        b'versionCode = 7 + 1\nversionName = "1.0"\n',
        b'versionCode = 7\nversionName = "1." + "0"\n',
    ],
)
def test_nonliteral_gradle_values(tmp_path, content):
    gradle = _gradle_file(tmp_path, "build.gradle.kts", content)

    assert read(tmp_path) is None
    with pytest.raises(VersionError, match="No Android version found"):
        write(tmp_path, 8, "2.0")
    assert gradle.read_bytes() == content


@pytest.mark.parametrize("code", [0, -1, 2_100_000_001, 1.5, "7", True])
def test_invalid_code_leaves_file_untouched(tmp_path, code):
    pubspec = tmp_path / "pubspec.yaml"
    original = b"version: 1.0+7"
    pubspec.write_bytes(original)

    with pytest.raises(VersionError, match="Version code"):
        write(tmp_path, code, "2.0")
    assert pubspec.read_bytes() == original


@pytest.mark.parametrize(
    "name",
    ["", " \t ", "a" * 101, "2'0", '2"0', "2+0", "2\n0", "2\r0", "2#0"],
)
def test_invalid_name_leaves_file_untouched(tmp_path, name):
    pubspec = tmp_path / "pubspec.yaml"
    original = b"version: 1.0+7"
    pubspec.write_bytes(original)

    with pytest.raises(VersionError, match="Version name"):
        write(tmp_path, 8, name)
    assert pubspec.read_bytes() == original


def test_bump_respects_code_limit(tmp_path):
    pubspec = tmp_path / "pubspec.yaml"
    pubspec.write_bytes(b"version: 1.0+2099999999")

    assert bump(tmp_path)[1].code == 2_100_000_000
    with pytest.raises(VersionError, match="Version code"):
        bump(tmp_path)
    assert pubspec.read_bytes() == b"version: 1.0+2100000000"


def test_missing_version(tmp_path):
    assert read(tmp_path) is None
    with pytest.raises(VersionError, match="No Android version found"):
        write(tmp_path, 8, "2.0")
    with pytest.raises(VersionError, match="No Android version found"):
        bump(tmp_path)
