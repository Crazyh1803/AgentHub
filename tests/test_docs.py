"""RV5: the documents agents are told to read name the files there are."""

import re
from pathlib import Path

from app.settings import ROOT

LISTED = ("app/*.py", "app/adapters/*.py", "app/phone/*.py", "app/tools/*.py", "config/*.yaml", "types/*.yaml",
          "themes/*.css", "web/*.js", "web/templates/*.html")


def layout() -> str:
    text = (ROOT / "ARCHITECTURE.md").read_text(encoding="utf-8")
    start = text.index("```\nagent-hub/")
    return text[start:text.index("\n```", start + 4)]


def test_the_layout_names_every_file():
    """A new file needs its line in ARCHITECTURE.md, "Repo layout"."""
    named = set(re.findall(r"[\w.-]+", layout()))
    files = [path for pattern in LISTED for path in ROOT.glob(pattern)
             if path.name != "__init__.py" and ".local." not in path.name]
    assert len(files) > 150
    made_by_the_hub = {"tool_catalog_accepted.yaml"}
    assert sorted(p.relative_to(ROOT).as_posix() for p in files if p.name not in named | made_by_the_hub) == []


def test_the_layout_names_no_python_file_that_is_gone():
    there = {path.name for folder in ("app", "tests") for path in (ROOT / folder).rglob("*.py")}
    entries = [line.split("#")[0] for line in layout().splitlines()]        # without the descriptions
    named = {name for entry in entries for name in re.findall(r"\w+\.py\b", entry)}
    assert len(named) > 80 and sorted(named - there) == []


def test_claude_md_points_at_files_that_exist():
    """CLAUDE.md told agents to read SPEC.md, which never existed."""
    text = (ROOT / "CLAUDE.md").read_text(encoding="utf-8")
    named = [name for name in re.findall(r"`([^`]+\.(?:md|yaml))`", text) if "wada" not in name]     # local only
    assert len(named) > 5
    assert [name for name in named if not (Path(ROOT) / name).is_file()] == []


def test_architecture_is_the_frame_and_links_every_feature_page():
    """RV19: about 400 lines of current structure; each feature on its own page."""
    text = (ROOT / "ARCHITECTURE.md").read_text(encoding="utf-8")
    assert len(text.splitlines()) < 450
    linked = set(re.findall(r"\]\((docs/[\w/.-]+\.md)\)", text))
    pages = {path.relative_to(ROOT).as_posix() for path in (ROOT / "docs" / "features").glob("*.md")}
    assert len(pages) > 30 and pages <= linked
    assert [name for name in linked if not (ROOT / name).is_file()] == []
