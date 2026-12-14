"""make-shortcut.ps1 gives the desktop shortcut the graphic-only icon."""
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "make-shortcut.ps1"


def test_shortcut_uses_the_hub_icon():
    text = SCRIPT.read_text(encoding="utf-8")
    assert r"web\icons\agent-hub.ico" in text
    assert '$shortcut.IconLocation = "$icon,0"' in text
    # only when the file exists, and before the shortcut is saved
    assert "Test-Path $icon" in text
    assert text.index("IconLocation") < text.index("$shortcut.Save()")


def test_the_icon_file_exists():
    assert (SCRIPT.parent / "web" / "icons" / "agent-hub.ico").is_file()
