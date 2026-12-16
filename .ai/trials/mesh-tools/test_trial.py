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


# --- review fixes (2026-12-16) ---------------------------------------------

import math  # noqa: E402
import os  # noqa: E402
import random  # noqa: E402
import subprocess  # noqa: E402

import measures  # noqa: E402
import procs  # noqa: E402
import trial  # noqa: E402


def test_two_closed_pieces_are_two_solids():
    cube = [[0, 1, 2, 3], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]]
    other = [[v + 8 for v in f] for f in cube]
    assert measures.shells(cube) == 1
    assert measures.shells(cube + other) == 2


def test_collision_split_excuses_only_the_render_mesh():
    model = [1.0, 0.2, 1.0]
    objs = [("UCX_a", [0.3, 0.2, 0.3]), ("hi", [0.99, 0.2, 1.0]), ("junk", [0.1, 0.1, 0.1])]
    hulls, companions = measures.split_collision(objs, model, 0.05)
    assert companions == ["hi"] and hulls == ["UCX_a", "junk"]      # junk is judged as a hull
    plain = [("box", [2.0, 2.0, 2.0])]
    assert measures.split_collision(plain, model, 0.05) == (["box"], [])


def test_sliding_the_whole_character_is_not_limb_motion():
    rng = random.Random(1)
    rest = [[rng.random(), rng.random(), rng.random()] for _ in range(50)]
    slide = [[[x + 0.3 * k, y, z] for x, y, z in rest] for k in range(4)]
    got = measures.clip_motion(slide, height=1.0)
    assert got["limb_motion"] < 1e-9 and got["travel"] > 0.8
    swing = [[list(p) for p in rest] for _ in range(4)]
    for p in swing[2][:10]:                                          # some limbs move mid-clip
        p[1] += 0.2
    assert measures.clip_motion(swing, 1.0)["limb_motion"] > 0.1


def test_an_oversized_box_overreaches():
    near = [0.01] * 100
    far = [0.5] * 100
    assert measures.overreach(near, diag=1.0) == 0.0
    assert measures.overreach(far, diag=1.0) == 1.0


def test_run_input_is_a_copy(tmp_path):
    src = tmp_path / "shared.glb"
    src.write_bytes(b"original")
    dst = trial.give_input(src, tmp_path / "work")
    dst.write_bytes(b"changed by an agent")
    assert src.read_bytes() == b"original"


def test_judge_sees_only_its_sheet(tmp_path):
    blind = tmp_path / "blind"
    blind.mkdir()
    (blind / "key.json").write_text("{}")
    (blind / "B-1.png").write_bytes(b"other")
    (blind / "A-1.png").write_bytes(b"mine")
    with judge_ai.judge_folder(blind / "A-1.png") as folder:
        assert sorted(p.name for p in folder.iterdir()) == ["sheet.png"]
        assert (folder / "sheet.png").read_bytes() == b"mine"
        assert blind not in folder.parents and folder != blind
    assert not folder.exists()


def sleeper() -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])


def test_cleanup_stops_marked_and_spares_unmarked(tmp_path):
    marked, unrelated = sleeper(), sleeper()
    try:
        procs.mark(tmp_path, marked.pid, sys.executable)
        got = procs.stop_marked(tmp_path)
        assert got["stopped"] == [marked.pid] and not got["failed"]
        assert marked.wait(10) is not None
        assert unrelated.poll() is None                              # never marked: still running
        assert not list(tmp_path.iterdir())
    finally:
        unrelated.kill()


def test_reused_pid_is_not_stopped(tmp_path):
    other = sleeper()
    try:
        (tmp_path / f"{other.pid}@hullyeah.exe@1").touch()          # pid now belongs to python
        assert procs.stop_marked(tmp_path) == {"stopped": [], "failed": []}
        assert other.poll() is None and not list(tmp_path.iterdir())
    finally:
        other.kill()


def test_reused_pid_of_the_same_program_is_not_stopped(tmp_path):
    other = sleeper()
    try:
        real = procs.mark(tmp_path, other.pid, sys.executable)
        pid, image, started = real.name.split("@")
        real.rename(tmp_path / f"{pid}@{image}@{int(started) - 1}")  # an earlier process with that pid
        assert procs.stop_marked(tmp_path) == {"stopped": [], "failed": []}
        assert other.poll() is None
    finally:
        other.kill()


def test_failed_stop_keeps_the_marker(tmp_path, monkeypatch):
    p = sleeper()
    try:
        procs.mark(tmp_path, p.pid, sys.executable)
        monkeypatch.setattr(procs._Proc, "terminate", lambda self, wait_s: False)
        assert procs.stop_marked(tmp_path)["failed"] == [p.pid]
        assert len(list(tmp_path.iterdir())) == 1
    finally:
        p.kill()


def test_first_output_is_timed_by_the_file_not_the_stream(tmp_path):
    out = tmp_path / "out.glb"
    fake = ("import sys, time, pathlib, json\n"
            "print(json.dumps({'type': 'system'}), flush=True)\n"
            f"pathlib.Path(r'{out}').write_bytes(b'x')\n"
            "time.sleep(4)\n"
            "print(json.dumps({'type': 'result', 'subtype': 'success'}), flush=True)\n")
    events, split_at, wall, timed_out = trial.stream_run(
        [sys.executable, "-c", fake], "", tmp_path, dict(os.environ), [out], 60, tmp_path / "s.jsonl")
    assert split_at is not None and split_at < 2.5 and wall >= 4 and not timed_out


def test_two_solids_touching_at_a_corner_are_two():
    cube = [[0, 1, 2, 3], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]]
    shared_corner = [[v + 7 if v else 6 for v in f] for f in cube]   # vertex 6 is in both cubes
    assert measures.shells(cube + shared_corner) == 2


def test_turning_the_whole_character_is_not_limb_motion():
    rng = random.Random(2)
    rest = [[rng.random(), rng.random(), rng.random()] for _ in range(60)]

    def turned(deg):
        c, s_ = math.cos(math.radians(deg)), math.sin(math.radians(deg))
        return [[c * x - s_ * y, s_ * x + c * y, z] for x, y, z in rest]

    frames = [turned(d) for d in (0, 30, 60, 30, 0)]                 # turns out and back
    got = measures.clip_motion(frames, 1.0)
    assert got["limb_motion"] < 1e-9 and got["loop"] < 1e-9


def test_hull_samples_follow_area():
    big = ((0, 0, 0), (10, 0, 0), (0, 10, 0))
    small = ((0, 0, 5), (0.1, 0, 5), (0, 0.1, 5))
    pts = measures.sample_triangles([big, small], 1000)
    assert len(pts) == 1000 and sum(1 for p in pts if p[2] == 0) > 990
    assert all(p[0] >= 0 and p[1] >= 0 and p[0] + p[1] <= 10 + 1e-9 for p in pts if p[2] == 0)


def test_an_unchecked_run_is_resumed_not_rerun(tmp_path):
    run = tmp_path / "bracket-sculta-01"
    (run / "work").mkdir(parents=True)
    assert trial.state(run) == "new"
    trial.write_json(run / "metrics.partial.json", {"run": "x"})
    assert trial.state(run) == "unchecked"
    (run / "metrics.json").write_text('{"run": "x", "check": {"pa')   # a write cut short
    assert trial.state(run) == "unchecked"
    trial.write_json(run / "metrics.json", {"run": "x", "check": {"pass": True}})
    assert trial.state(run) == "done" and not list(run.glob("*.tmp"))
