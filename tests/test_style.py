"""RV21: the design system: base.css keeps to its scale, and the style page shows every part."""

import re

from app.settings import ROOT

CSS = (ROOT / "web" / "base.css").read_text(encoding="utf-8")


def test_every_text_size_is_one_of_the_five():
    sizes = re.findall(r"(?<![\w-])font-size:\s*([^;]+);", CSS)
    assert len(sizes) > 30
    assert sorted({size for size in sizes if not re.fullmatch(r"var\(--t[1-5]\)", size)}) == []


def test_spacing_keeps_to_the_six_steps():
    """A padding, margin or gap of 4px or more is a step; smaller nudges may stay."""
    loose = []
    for prop, value in re.findall(r"(?<![\w-])((?:padding|margin|gap|row-gap|column-gap)(?:-[a-z]+)*):\s*([^;]+);", CSS):
        for number, unit in re.findall(r"(?<![\w.-])([0-9]*\.?[0-9]+)(rem|em|px)\b", value):
            size = float(number) * (16 if unit != "px" else 1)
            if size >= 4:
                loose.append(f"{prop}: {value}")
    assert loose == []


def test_the_style_page_shows_every_part(client):
    page = client.get("/style").text
    for part in ("--t1", "--t5", "--s1", "--s6", 'class="quiet"', 'class="danger"', 'class="small"',
                 'class="chip accent"', 'class="empty"', 'class="error box"', "<textarea"):
        assert part in page, part
    assert 'href="/style"' in client.get("/settings").text
