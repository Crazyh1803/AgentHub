"""Which tests are slow, and one part of a full run (RV4). conftest.py uses both.

    python -m pytest -m "not slow"     the fast set, for every change
    python -m pytest                   everything, before a merge
    python -m pytest --shard 2/6       the second of six equal parts; CI runs all six at once
"""

import re

# Tests with these fixtures start the whole app or make git projects. They are
# a third of the tests and nearly 90% of the time (measured 2026-12-20).
SLOW_FIXTURES = {"client", "git_identity"}


def is_slow(fixture_names) -> bool:
    return not SLOW_FIXTURES.isdisjoint(fixture_names)


def parse(text: str) -> tuple[int, int]:
    """"2/6" -> (2, 6). Raises ValueError."""
    match = re.fullmatch(r"(\d+)/(\d+)", text)
    part, parts = (int(match[1]), int(match[2])) if match else (0, 0)
    if not 1 <= part <= parts:
        raise ValueError(f"--shard needs PART/PARTS, e.g. 2/6, not {text!r}")
    return part, parts


def shard(items: list, part: int, parts: int) -> list:
    """Every `parts`-th test: slow files are spread over all the parts, and
    each test is in exactly one."""
    return items[part - 1::parts]
