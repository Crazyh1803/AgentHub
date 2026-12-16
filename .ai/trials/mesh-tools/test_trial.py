"""Offline tests of the trial's numbers and blinding (no Claude, no Blender).

    .venv/Scripts/python -m pytest .ai/trials/mesh-tools/test_trial.py -q
"""

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import judge_ai  # noqa: E402
import metrics  # noqa: E402


def msg(mid: str, inp=0, out=0, cw=0, cr=0) -> dict:
    return {"type": "assistant", "message": {"id": mid, "usage": {
        "input_tokens": inp, "output_tokens": out,
        "cache_creation_input_tokens": cw, "cache_read_input_tokens": cr}}}


def test_tokens_split_at_first_output():
    events = [(1.0, {"type": "system"}), (2.0, msg("a", 10, 100)), (2.5, msg("a", 10, 100)),
              (5.0, msg("b", 20, 50, cr=1000)), (6.0, {"type": "user"})]
    got = metrics.split_tokens(events, split_at=4.0)
    assert got["create"] == {"input": 10, "output": 100, "cache_write": 0, "cache_read": 0}
    assert got["verify"] == {"input": 20, "output": 50, "cache_write": 0, "cache_read": 1000}


def test_repeated_message_keeps_first_arrival():
    # a message whose first block came before the output is create, even if
    # its later blocks arrive after
    events = [(3.0, msg("a", 1, 1)), (5.0, msg("a", 1, 7))]
    got = metrics.split_tokens(events, split_at=4.0)
    assert got["create"]["output"] == 7 and got["verify"]["output"] == 0


def test_no_output_means_all_create():
    got = metrics.split_tokens([(1.0, msg("a", 5, 5)), (9.0, msg("b", 5, 5))], split_at=None)
    assert got["create"]["input"] == 10 and got["verify"]["input"] == 0


def test_cost_split_weights_output_and_cache():
    tokens = {"create": {"input": 0, "output": 100, "cache_write": 0, "cache_read": 0},
              "verify": {"input": 0, "output": 0, "cache_write": 0, "cache_read": 5000}}
    got = metrics.split_cost(1.0, tokens)
    assert got == {"create": 0.5, "verify": 0.5}        # 100*5 == 5000*0.1
    assert metrics.split_cost(None, tokens) == {"create": None, "verify": None}


def test_summarize_reads_result_and_tool_log():
    events = [(1.0, msg("a", 1, 2)), (8.0, {"type": "result", "subtype": "success", "is_error": False,
                                            "num_turns": 3, "duration_api_ms": 4200, "total_cost_usd": 0.01})]
    log = [json.dumps({"seconds": 0.2, "waited_s": 0, "rc": 0}),
           json.dumps({"seconds": 1.3, "waited_s": 2.0, "rc": 1})]
    got = metrics.summarize(events, None, 9.5, log)
    assert got["finished"] and got["turns"] == 3 and got["model_s"] == 4.2
    assert got["tool_s"] == 1.5 and got["tool_wait_s"] == 2.0 and got["tool_failures"] == 1
    assert got["tokens_total"] == {"create": 3, "verify": 0}


def test_blind_codes_hide_the_arm(tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    for arm in ("sculta", "blender"):
        for n in (1, 2):
            d = runs / f"crate-{arm}-{n:02d}"
            d.mkdir(parents=True)
            (d / "sheet.png").write_bytes(b"png")
    (runs / "crate-sculta-03").mkdir()             # no sheet: left out
    monkeypatch.setattr(judge_ai, "RUNS", runs)
    monkeypatch.setattr(judge_ai, "BLIND", tmp_path / "blind")
    key = judge_ai.blind("crate")
    files = sorted(p.name for p in (tmp_path / "blind" / "crate").glob("*.png"))
    assert len(files) == 4 and all("sculta" not in f and "blender" not in f for f in files)
    assert sorted(key.values()) == sorted(f"crate-{a}-{n:02d}" for a in ("sculta", "blender") for n in (1, 2))
    letters = {code[0] for code in key}
    assert letters == {"A", "B"}
    assert len({key[c].split("-")[1] for c in key if c.startswith("A")}) == 1   # one arm per letter


def test_parse_score():
    assert judge_ai.parse_score('ok {"score": 4, "why": "clean"}') == {"score": 4, "why": "clean"}
    assert judge_ai.parse_score('{"score": 9}')["score"] is None
    assert judge_ai.parse_score("no json")["score"] is None
