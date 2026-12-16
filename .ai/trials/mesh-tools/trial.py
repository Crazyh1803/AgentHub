"""Mesh-tools trial runner (MT3-MT4, .ai/plans/mesh-tools.md).

    python trial.py prep                      link the raw meshes, sample them, make fighter_20k
    python trial.py run <task> <arm> [--runs N] [--first K] [--redo]
    python trial.py check <run id>            redo the shared check of one run

Each run: a fresh folder outside the repo (so no CLAUDE.md is found above
it), the task's brief plus the arm's own tool guide on stdin, and
`claude -p` on the trial model with only Bash/Read/Write/Edit/Glob/Grep, no
settings or MCP servers, and permission to run one command: the arm's tool,
through a timing shim. Then the files are copied to runs/<run id>/ and the
shared Blender check writes check.json and sheet.png there.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(HERE))

import metrics  # noqa: E402

RUNS, INPUTS = HERE / "runs", HERE / "inputs"
WORK_ROOT = Path(tempfile.gettempdir()) / "mesh-trials"
BIG_FILE = 50 * 1024 * 1024        # intermediate files over this are not kept
TOOLS = "Bash,Read,Write,Edit,Glob,Grep"
# Harmless shell commands every arm may also run, so no arm wastes turns on refusals.
SHELL_OK = ("ls", "mkdir", "cat", "head", "tail", "echo")
# Long tool runs (minutes on a 2.4M-triangle mesh) must stay in the foreground:
# Claude's 2-minute Bash default would move them to the background, and a
# print-mode agent then ends its turn while the tool is still running.
# One call may run 10 minutes (Blender's longest in the smoke runs: ~2 min);
# the shim stops it then, so a hung tool costs 10 minutes, not the whole run.
TOOL_CALL_LIMIT_S = 600
AGENT_ENV = {"BASH_DEFAULT_TIMEOUT_MS": str((TOOL_CALL_LIMIT_S + 60) * 1000),
             "BASH_MAX_TIMEOUT_MS": str((TOOL_CALL_LIMIT_S + 60) * 1000),
             "CLAUDE_CODE_DISABLE_BACKGROUND_TASKS": "1", "TRIAL_TOOL_TIMEOUT_S": str(TOOL_CALL_LIMIT_S)}

RULES = """
## How to work

- Work only in this folder. The one program you may run (with Bash) is
  `{cmd}`; nothing else will run.
- Write the files the task names. Scripts and scratch files may go in this
  folder too.
- Before you finish, check your result with `{cmd}` (inspect it, print its
  sizes and triangle counts, render a preview and look at it) and fix what
  is wrong.
- A tool run can take minutes on a big mesh: run it and wait for it. Any
  one command is stopped after 10 minutes.
- When the outputs are right, reply DONE and stop.
"""


def config() -> dict:
    return yaml.safe_load((HERE / "tasks.yaml").read_text(encoding="utf-8"))


def hub_yaml(name: str) -> dict:
    return yaml.safe_load((REPO / "config" / name).read_text(encoding="utf-8")) or {}


def executable(tool: str) -> str:
    """The real program, from the hub's capabilities.yaml (or PATH)."""
    entry = hub_yaml("capabilities.yaml").get(tool) or {}
    path = (entry.get("executable") or "").strip()
    found = path or shutil.which(entry.get("command") or tool)
    if not found:
        sys.exit(f"{tool}: not found (capabilities.yaml or PATH)")
    return str(Path(found).expanduser())


def blender() -> str:
    return executable("blender")


def guide(arm: str) -> str:
    if arm == "sculta":
        from app.tools.sculta import Sculta
        text = Sculta().guide()
    elif arm == "hullyeah":
        text = subprocess.run([executable("hullyeah"), "spec"], capture_output=True, text=True,
                              encoding="utf-8").stdout
    elif arm == "bonedry":
        text = (Path(executable("bonedry")).parent / "SKILL.md").read_text(encoding="utf-8")
    else:
        mesh_finish = (REPO / "app" / "tools" / "scripts" / "mesh_finish.py").as_posix()
        text = (HERE / "guides" / "blender.md").read_text(encoding="utf-8").replace("MESH_FINISH", mesh_finish)
    if not text or not text.strip():
        sys.exit(f"no guide for {arm}")
    return text.strip()


def make_shims(arm: str, cmd: str, folder: Path) -> None:
    """`<cmd>` (sh, for Git Bash) and `<cmd>.cmd` calling shim.py with the real program."""
    folder.mkdir(parents=True, exist_ok=True)
    py, shim, real = (Path(sys.executable).as_posix(), (HERE / "shim.py").as_posix(),
                      Path(executable(arm)).as_posix())
    (folder / cmd).write_text(f'#!/bin/sh\nexec "{py}" "{shim}" {arm} "{real}" "$@"\n',
                              encoding="utf-8", newline="\n")
    (folder / f"{cmd}.cmd").write_text(f'@"{py}" "{shim}" {arm} "{real}" %*\r\n', encoding="utf-8")


def link_or_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def claude_command(cfg: dict, cmd: str, model: str | None = None) -> list[str]:
    return [shutil.which("claude") or "claude", "-p", "--model", model or cfg["model"],
            "--output-format", "stream-json", "--verbose",
            "--restricted", "--setting-sources", "", "--strict-mcp-config", "--no-session-persistence",
            "--permission-mode", "acceptEdits", "--tools", TOOLS,
            "--allowedTools", ",".join(f"Bash({c}:*)" for c in (cmd, *SHELL_OK)),
            "--max-budget-usd", str(cfg["max_budget_usd"])]


def kill_tree(proc: subprocess.Popen, killed: list, running: Path | None = None) -> None:
    """Stop Claude and every program it started: its own process tree, and the
    tool runs the shim marked in `running/` (Git Bash starts them outside it)."""
    killed.append(True)
    pids = [proc.pid] + ([int(p.name) for p in running.iterdir()] if running and running.is_dir() else [])
    for pid in pids:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True)
        else:
            try:
                os.kill(pid, 9)
            except OSError:
                pass


SWEEP_PS = r"""
$since = [datetime]::Parse($env:TRIAL_SINCE)
Get-CimInstance Win32_Process | Where-Object { $_.CreationDate -ge $since -and $_.ExecutablePath -and
  $_.ExecutablePath.Replace('\','/') -ieq $env:TRIAL_EXE -and
  ($env:TRIAL_NEED -eq '' -or $_.CommandLine -like "*$($env:TRIAL_NEED)*") } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force; $_.ProcessId }
"""


def sweep(arm: str, since: datetime) -> list[int]:
    """Stop any run of the arm's tool started since `since` that is still going
    (a Bash time-out can leave one behind). Blender: only headless ones, so a
    Blender window Dan has open is never touched. Windows only."""
    if os.name != "nt":
        return []
    real = Path(executable(arm))
    if real.suffix.lower() == ".cmd":          # sculta: node runs the WASM engine
        return []
    env = {**os.environ, "TRIAL_SINCE": since.isoformat(), "TRIAL_EXE": real.as_posix(),
           "TRIAL_NEED": "--background" if arm == "blender" else ""}
    done = subprocess.run(["powershell", "-NoProfile", "-Command", SWEEP_PS], env=env,
                          capture_output=True, text=True)
    return [int(x) for x in done.stdout.split() if x.isdigit()]


def stream_run(command: list[str], prompt: str, cwd: Path, env: dict, outputs: list[Path],
               timeout_s: float, stream_file: Path) -> tuple[list, float | None, float, bool]:
    """Run Claude, timestamping each stream line; note when the first output appears.
    The last value is True when the run was stopped at the time limit."""
    events: list[tuple[float, dict]] = []
    split_at = None
    t0 = time.monotonic()
    proc = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
    killed: list = []
    timer = threading.Timer(timeout_s, kill_tree, (proc, killed, stream_file.with_name("running")))
    timer.start()
    try:
        proc.stdin.write(prompt)
        proc.stdin.close()
        with open(stream_file, "w", encoding="utf-8") as raw:
            for line in proc.stdout:
                t = time.monotonic() - t0
                raw.write(line)
                try:
                    events.append((t, json.loads(line)))
                except json.JSONDecodeError:
                    continue
                if split_at is None and any(p.exists() for p in outputs):
                    split_at = t
        proc.wait()
    finally:
        timer.cancel()
    return events, split_at, time.monotonic() - t0, bool(killed)


def keep_files(work: Path, dest: Path) -> list[str]:
    """Copy what the agent made (not in/) to the run folder; skip huge scratch files."""
    skipped = []
    for path in work.rglob("*"):
        rel = path.relative_to(work)
        if not path.is_file() or rel.parts[0] == "in":
            continue
        if path.stat().st_size > BIG_FILE and rel.parts[0] != "out":
            skipped.append(f"{rel.as_posix()} ({path.stat().st_size // 2**20} MB)")
            continue
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    return skipped


def run_one(cfg: dict, task: str, arm: str, n: int) -> dict:
    spec = cfg["tasks"][task]
    cmd = cfg["arms"][arm]["command"]
    run_id = f"{task}-{arm}-{n:02d}"
    run_dir, work = RUNS / run_id, WORK_ROOT / run_id
    shutil.rmtree(work, ignore_errors=True)
    shutil.rmtree(run_dir, ignore_errors=True)
    (work / "out").mkdir(parents=True)
    run_dir.mkdir(parents=True)
    if spec.get("input"):
        link_or_copy(INPUTS / f"{spec['input']}.glb", work / "in" / "raw.glb")
    shims = WORK_ROOT / "_shims" / arm
    make_shims(arm, cmd, shims)
    tool_log = run_dir / "tools.jsonl"
    tool_log.touch()
    env = {**os.environ, **AGENT_ENV, "PATH": str(shims) + os.pathsep + os.environ["PATH"],
           "TRIAL_TOOL_LOG": str(tool_log)}
    brief = (HERE / "briefs" / spec["brief"]).read_text(encoding="utf-8").strip()
    prompt = f"{brief}\n{RULES.format(cmd=cmd)}\n## Tool guide: {cmd}\n\n{guide(arm)}\n"
    (run_dir / "prompt.md").write_text(prompt, encoding="utf-8")
    outputs = [work / o for o in spec["outputs"]]
    print(f"[{run_id}] running {cfg['model']} ...", flush=True)
    started = datetime.now()
    limit = spec.get("run_timeout_minutes", cfg["run_timeout_minutes"])
    events, split_at, wall, timed_out = stream_run(claude_command(cfg, cmd), prompt, work, env, outputs,
                                                   limit * 60, run_dir / "stream.jsonl")
    leftovers = sweep(arm, started)
    result = {"run": run_id, "task": task, "arm": arm, "model": cfg["model"],
              **metrics.summarize(events, split_at, wall, tool_log.read_text(encoding="utf-8").splitlines()),
              "timed_out": timed_out, "time_limit_min": limit, "leftover_tool_processes": leftovers,
              "outputs_present": [o for o, p in zip(spec["outputs"], outputs) if p.exists()],
              "skipped_files": keep_files(work, run_dir / "work")}
    (run_dir / "metrics.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    result["check"] = check(cfg, run_id)
    (run_dir / "metrics.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    shutil.rmtree(work, ignore_errors=True)
    print(f"[{run_id}] wall {result['wall_s']} s, tokens {result['tokens_total']}, "
          f"check {'PASS' if result['check'].get('pass') else 'FAIL'}", flush=True)
    return result


def run_blender(script: str, args: list[str], timeout_s: float = 1800) -> subprocess.CompletedProcess:
    from app.heavy_lock import HeavyLock, load_config
    with HeavyLock("blender", load_config()):
        return subprocess.run([blender(), "--background", "--factory-startup", "--python",
                               str(HERE / script), "--", *args],
                              capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout_s)


def check(cfg: dict, run_id: str) -> dict:
    """The shared Blender check of one run: check.json + sheet.png in its folder."""
    run_dir = RUNS / run_id
    task = run_id.rsplit("-", 2)[0]
    spec = cfg["tasks"][task]
    job = {"kind": spec["kind"], "check": spec["check"], "outputs": spec["outputs"],
           "out_root": (run_dir / "work").as_posix(), "report": (run_dir / "check.json").as_posix(),
           "sheet": (run_dir / "sheet.png").as_posix(),
           "samples": (INPUTS / f"{spec.get('input')}.samples.json").as_posix()}
    job_file = run_dir / "check_job.json"
    job_file.write_text(json.dumps(job, indent=2), encoding="utf-8")
    done = run_blender("check_blender.py", [str(job_file)])
    (run_dir / "check.log").write_text(done.stdout[-20000:], encoding="utf-8")
    try:
        return json.loads((run_dir / "check.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"pass": False, "error": "check did not finish; see check.log"}


def prep(cfg: dict) -> None:
    root = Path(str(hub_yaml("settings.yaml")["projects_root"])).expanduser()
    jobs = []
    for name, rel in cfg["inputs"].items():
        link_or_copy(root / rel, INPUTS / f"{name}.glb")
        jobs.append({"name": name, "sample": True})
    for name, d in (cfg.get("derived") or {}).items():
        jobs.append({"name": name, "from": d["from"], "tris": d["tris"], "remesh": bool(d.get("remesh"))})
    job_file = INPUTS / "prep_job.json"
    job_file.write_text(json.dumps({"inputs": INPUTS.as_posix(), "jobs": jobs}, indent=2), encoding="utf-8")
    done = run_blender("prep_blender.py", [str(job_file)])
    print("\n".join(line for line in done.stdout.splitlines() if line.startswith("TRIAL:")))
    if done.returncode:
        sys.exit(done.stdout[-3000:])


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("prep")
    r = sub.add_parser("run")
    r.add_argument("task")
    r.add_argument("arm")
    r.add_argument("--runs", type=int)
    r.add_argument("--first", type=int, default=1)
    r.add_argument("--redo", action="store_true")
    c = sub.add_parser("check")
    c.add_argument("run_id")
    a = parser.parse_args()
    cfg = config()
    if a.cmd == "prep":
        prep(cfg)
    elif a.cmd == "check":
        print(json.dumps(check(cfg, a.run_id), indent=2))
    else:
        if a.arm not in cfg["tasks"][a.task]["arms"]:
            sys.exit(f"{a.arm} is not an arm of {a.task}")
        for n in range(a.first, a.first + (a.runs or cfg["runs_per_arm"])):
            if (RUNS / f"{a.task}-{a.arm}-{n:02d}" / "metrics.json").exists() and not a.redo:
                print(f"skip {a.task}-{a.arm}-{n:02d} (done; --redo to run again)")
                continue
            run_one(cfg, a.task, a.arm, n)


if __name__ == "__main__":
    main()
