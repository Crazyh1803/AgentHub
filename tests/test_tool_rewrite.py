import pytest

from app import tool_rewrite
from app.tools.base import ParamError

PREVIOUS = ("prompt=a single bamboo walking frame for an elderly sloth, plain white background\n"
            "count=1\nname=bamboo_walker\nout=assets/concepts")


def test_plain_words_are_not_parameters_but_name_value_lines_are():
    assert not tool_rewrite.is_params("Make this look more like a walker and less like a chair")
    assert tool_rewrite.is_params("prompt=a walker\ncount=2")
    assert tool_rewrite.is_params("")


def test_the_brief_carries_the_help_the_last_parameters_and_the_request():
    brief = tool_rewrite.rewrite_brief("comfyui", "Parameters:\n  prompt= required", PREVIOUS,
                                       "more like a walker, less like a chair")
    assert "## The tool's help\nParameters:\n  prompt= required" in brief
    assert "## The parameters the last run used\nprompt=a single bamboo" in brief
    assert brief.rstrip().endswith("## The request\nmore like a walker, less like a chair")
    assert "only name=value lines" in brief and "negatives" in brief


def test_merge_keeps_what_qwen_left_out_and_records_the_request():
    answer = ("Here you go:\n```\nprompt=an upright bamboo walker frame with four legs and two hand grips, "
              "tall, for an elderly sloth, plain white background\n```")
    merged = tool_rewrite.merge(PREVIOUS, answer, "Make this look more\nlike a walker")
    assert merged.splitlines() == [
        "# asked: Make this look more like a walker",
        "prompt=an upright bamboo walker frame with four legs and two hand grips, tall, "
        "for an elderly sloth, plain white background",
        "count=1", "name=bamboo_walker", "out=assets/concepts",
    ]
    assert tool_rewrite.is_params(merged)                       # ready to send as it is
    assert tool_rewrite.previous_params(merged).startswith("prompt=an upright")   # the next follow-up


def test_an_answer_with_no_parameters_is_refused():
    with pytest.raises(ParamError):
        tool_rewrite.merge(PREVIOUS, "I can't help with that.", "walker")
