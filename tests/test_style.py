"""RV21: the design system: base.css keeps to its scale, and the style page shows every part."""

import re

from app.settings import ROOT

CSS = (ROOT / "web" / "base.css").read_text(encoding="utf-8")


def test_every_text_size_is_one_of_the_five():
    sizes = re.findall(r"(?<![\w-])font-size:\s*([^;]+);", CSS)
    assert len(sizes) > 30
    assert sorted({size for size in sizes if not re.fullmatch(r"var\(--t[1-5]\)", size)}) == []


STEP = r"var\(--s[1-6]\)"
NOT_SPACING = {"padding-left: 100%"}        # .ticker > span: where the scrolling text starts
SPACE = re.compile(rf"0|auto|inherit|{STEP}|calc\(-1 \* {STEP}\)|[0-9]*\.?[0-9]+(rem|em|px)")


def _small(token: str) -> bool:
    number = re.fullmatch(r"([0-9]*\.?[0-9]+)(rem|em|px)", token)
    return number is None or float(number[1]) * (1 if number[2] == "px" else 16) < 4


def test_spacing_keeps_to_the_six_steps():
    """Each padding, margin or gap is a step, zero, auto, or a nudge under 4px."""
    loose = []
    for prop, value in re.findall(r"(?<![\w-])((?:padding|margin|gap|row-gap|column-gap)(?:-[a-z]+)*):\s*([^;]+);", CSS):
        tokens = re.findall(r"calc\([^)]*\)\)?|\S+", value.replace("!important", ""))
        if f"{prop}: {value}" not in NOT_SPACING and not all(SPACE.fullmatch(token) and _small(token) for token in tokens):
            loose.append(f"{prop}: {value}")
    assert len(re.findall(r"var\(--s[1-6]\)", CSS)) > 200
    assert loose == []


def test_the_style_page_shows_every_part(client):
    page = client.get("/style").text
    for part in ("--t1", "--t5", "--s1", "--s6", 'class="quiet"', 'class="danger"', 'class="small"',
                 'class="chip accent"', 'class="empty"', 'class="error box"', "<textarea"):
        assert part in page, part
    assert 'href="/style"' in client.get("/settings").text
