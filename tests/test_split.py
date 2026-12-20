"""RV4: the fast set and the parts CI runs at once."""

import re

import pytest
import yaml

from app.settings import ROOT
from tests import split

WORKFLOW = ROOT / ".github" / "workflows" / "tests.yml"


def test_the_parts_together_hold_every_test_once():
    tests = list(range(101))
    parts = [split.shard(tests, n, 6) for n in range(1, 7)]
    assert sorted(sum(parts, [])) == tests
    assert max(map(len, parts)) - min(map(len, parts)) <= 1


@pytest.mark.parametrize("text", ["", "3", "0/6", "7/6", "1/0", "a/b", "1/6/2", "-1/6"])
def test_a_wrong_part_is_refused(text):
    with pytest.raises(ValueError, match="PART/PARTS"):
        split.parse(text)
    assert split.parse("6/6") == (6, 6)


def test_tests_that_start_the_app_or_git_are_slow():
    assert split.is_slow(["tmp_path", "client"]) and split.is_slow(["git_identity"])
    assert not split.is_slow(["tmp_path", "settings"])


def test_this_test_is_fast(request):
    assert request.node.get_closest_marker("slow") is None


def test_an_app_test_is_marked_slow(request, client):
    assert request.node.get_closest_marker("slow") is not None


def test_ci_runs_every_part():
    """A part missing from the workflow would be tests nobody runs."""
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    parts = workflow["jobs"]["part"]["strategy"]["matrix"]["part"]
    asked = re.search(r"--shard \$\{\{ matrix\.part \}\}/(\d+)", WORKFLOW.read_text(encoding="utf-8"))
    assert parts == list(range(1, int(asked[1]) + 1))
    assert workflow["jobs"]["tests"]["needs"] == "part"
