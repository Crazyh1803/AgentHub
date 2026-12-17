"""Dan's judging page (MT5).

    python judge_page.py blind              judge.html: blind sheets, score boxes
    python judge_page.py reveal SCORES.json judge.html again, with the key and report

The blind page holds no key: nothing in it says which arm made a sheet.
Dan scores every sheet 1-5, presses Copy scores and pastes the JSON in chat;
it is saved as dan_scores.json and only then is the reveal page built, with
the arms named and the report (quality, speed, tokens per arm).
"""

import html
import json
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from judge_ai import BLIND, task_runs  # noqa: E402
from metrics import weighted  # noqa: E402
from trial import config  # noqa: E402

PAGE = HERE / "judge.html"
TASK_ORDER = ["bracket", "crate", "condition_fighter", "condition_walker", "rig"]
TITLES = {"bracket": "Bracket (Sculta vs Blender)", "crate": "Crate (Sculta vs Blender)",
          "condition_fighter": "Conditioning: fighter (Hullyeah vs Blender)",
          "condition_walker": "Conditioning: walker (Hullyeah vs Blender)",
          "rig": "Rig and animate (BoneDry vs Blender)"}
BLIND_TITLES = {k: v.split(" (")[0] for k, v in TITLES.items()}
SHEET_NOTE = {"part": "Front, side, top and three-quarter views.",
              "condition": "Top row: LOD0 front, side, top, three-quarter. Bottom row: LOD1, "
                           "LOD2, then the collision hulls (one colour each) front and three-quarter.",
              "rig": "Top row: six frames of the idle clip. Bottom row: six frames of the walk clip."}


def codes(task: str) -> list[str]:
    """The task's sheet codes in the order shown: A-1, B-1, A-2, B-2 ..."""
    got = [p.stem for p in (BLIND / task).glob("*.png")]
    return sorted(got, key=lambda c: (int(c.split("-")[1]), c.split("-")[0]))


def median(values: list) -> float | None:
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


def mean(values: list) -> float | None:
    values = [v for v in values if v is not None]
    return round(sum(values) / len(values), 2) if values else None


def cost_rate(all_metrics: list[dict]) -> float | None:
    """Dollars per weighted token, from runs that report a cost: used to
    estimate the cost of runs that timed out (Claude gives them no cost line)."""
    rates = []
    for m in all_metrics:
        w = weighted(m["tokens"]["create"]) + weighted(m["tokens"]["verify"])
        if m.get("cost_usd") and w > 0:
            rates.append(m["cost_usd"] / w)
    return median(rates)


def run_cost(m: dict, rate: float | None) -> tuple[float | None, bool]:
    """(cost, estimated?) for one run."""
    if m.get("cost_usd") is not None:
        return m["cost_usd"], False
    if rate is None:
        return None, True
    return rate * (weighted(m["tokens"]["create"]) + weighted(m["tokens"]["verify"])), True


def arm_report(runs: list[dict], ai: dict, dan: dict, rate: float | None) -> dict:
    """One arm's line of the report. `runs` are metrics dicts with a `code`
    (None when the run made no sheet)."""
    costs = [run_cost(m, rate) for m in runs]
    coded = [m["code"] for m in runs if m.get("code")]
    return {
        "runs": len(runs),
        "passed": sum(1 for m in runs if (m.get("check") or {}).get("pass")),
        "timed_out": sum(1 for m in runs if m.get("timed_out")),
        "ai_score": mean([(ai.get(c) or {}).get("score") for c in coded]),
        "dan_score": mean([(dan.get(c) or {}).get("score") for c in coded]),
        "wall_s": median([m.get("wall_s") for m in runs]),
        # Claude reports model time only for a run that finished
        "model_s": median([m.get("model_s") for m in runs if m.get("finished")]),
        "tool_s": median([m.get("tool_s") for m in runs]),
        "create_tokens": median([m["tokens_total"]["create"] for m in runs]),
        "verify_tokens": median([m["tokens_total"]["verify"] for m in runs]),
        "total_tokens": median([m["tokens_total"]["create"] + m["tokens_total"]["verify"] for m in runs]),
        "cost_usd": round(sum(c for c, _ in costs if c is not None), 4),
        "cost_estimated": sum(1 for c, est in costs if est and c is not None),
    }


def load_task(task: str) -> tuple[dict, dict, dict]:
    """(key, ai scores, metrics by run name) for a task."""
    folder = BLIND / task
    key = json.loads((folder / "key.json").read_text(encoding="utf-8"))
    ai_path = folder / "ai_scores.json"
    ai = json.loads(ai_path.read_text(encoding="utf-8")) if ai_path.exists() else {}
    metrics = {r.name: json.loads((r / "metrics.json").read_text(encoding="utf-8"))
               for r in task_runs(task) if (r / "metrics.json").exists()}
    return key, ai, metrics


def report(dan: dict) -> dict:
    """{task: {arm: arm_report}} for every task."""
    loaded = {t: load_task(t) for t in TASK_ORDER}
    rate = cost_rate([m for _, _, ms in loaded.values() for m in ms.values()])
    out = {}
    for task, (key, ai, metrics) in loaded.items():
        by_run = {run: code for code, run in key["codes"].items()}
        out[task] = {}
        for arm in key["arms"]:
            runs = [dict(m, code=by_run.get(name)) for name, m in metrics.items() if m["arm"] == arm]
            out[task][arm] = arm_report(runs, ai, dan.get(task, {}), rate)
    return out


# ---------------------------------------------------------------- the page

def fmt(value, unit: str = "", digits: int = 0) -> str:
    if value is None:
        return "–"
    if unit == "tok":
        return f"{value / 1e6:.2f}M" if value >= 1e6 else f"{value / 1e3:.0f}k"
    return f"{value:.{digits}f}{unit}"


def sheet_cards(task: str, reveal: dict | None) -> str:
    cards = []
    for code in codes(task):
        who = ""
        if reveal:
            run = reveal["key"]["codes"][code]
            ai = reveal["ai"].get(code) or {}
            dan = reveal["dan"].get(code) or {}
            who = (f'<p class="who">{html.escape(run)} · you {dan.get("score", "–")}'
                   f' · AI {ai.get("score", "–")}</p>'
                   f'<p class="why">AI: {html.escape(ai.get("why", ""))}</p>')
        cards.append(f'''<figure class="card" data-task="{task}" data-code="{code}">
  <a href="blind/{task}/{code}.png" target="_blank"><img src="blind/{task}/{code}.png" alt="sheet {code}" loading="lazy"></a>
  <figcaption><b>{code}</b>
    <span class="scores">{"".join(f'<label><input type="radio" name="{task}-{code}" value="{n}"> {n}</label>' for n in range(1, 6))}</span>
    <input class="note" type="text" placeholder="note (optional)">
  </figcaption>{who}
</figure>''')
    return "\n".join(cards)


def report_table(task: str, rows: dict, arms: dict) -> str:
    head = ("<tr><th>Arm</th><th>Check pass</th><th>Your score</th><th>AI score</th>"
            "<th>Wall s</th><th>Model s</th><th>Tool s</th><th>Create tok</th>"
            "<th>Verify tok</th><th>Total tok</th><th>Cost (5 runs)</th></tr>")
    body = []
    for arm, r in rows.items():
        est = f' <small>({r["cost_estimated"]} est.)</small>' if r["cost_estimated"] else ""
        timed = f' <small>({r["timed_out"]} timed out)</small>' if r["timed_out"] else ""
        body.append(f"<tr><td>{arms[arm]} = <b>{arm}</b></td><td>{r['passed']}/{r['runs']}{timed}</td>"
                    f"<td>{fmt(r['dan_score'], digits=2)}</td><td>{fmt(r['ai_score'], digits=2)}</td>"
                    f"<td>{fmt(r['wall_s'])}</td><td>{fmt(r['model_s'])}</td><td>{fmt(r['tool_s'])}</td>"
                    f"<td>{fmt(r['create_tokens'], 'tok')}</td><td>{fmt(r['verify_tokens'], 'tok')}</td>"
                    f"<td>{fmt(r['total_tokens'], 'tok')}</td><td>${r['cost_usd']:.3f}{est}</td></tr>")
    return f'<table class="report">{head}{"".join(body)}</table>'


def build(dan: dict | None = None) -> str:
    cfg = config()
    reveal = dan is not None
    rows = report(dan) if reveal else {}
    sections = []
    for task in TASK_ORDER:
        spec = cfg["tasks"][task]
        brief = (HERE / "briefs" / spec["brief"]).read_text(encoding="utf-8").strip()
        extra = None
        table = ""
        if reveal:
            key, ai, _ = load_task(task)
            extra = {"key": key, "ai": ai, "dan": dan.get(task, {})}
            table = report_table(task, rows[task], key["arms"])
        title = TITLES[task] if reveal else BLIND_TITLES[task]
        sections.append(f'''<section id="{task}">
<h2>{html.escape(title)}</h2>
{table}
<details><summary>The brief (same for both)</summary><pre>{html.escape(brief)}</pre></details>
<p class="hint">{SHEET_NOTE[spec["kind"]]} Click a sheet to open it full size.</p>
<div class="grid">
{sheet_cards(task, extra)}
</div>
</section>''')
    # Inside <script>: "<" escaped, so a note holding </script> can't end it.
    saved = json.dumps(dan or {}).replace("<", "\\u003c")
    status = ("Revealed. Your scores are filled in from dan_scores.json." if reveal else
              "Blind: nothing on this page says which tool made a sheet. Score every sheet "
              "1-5 (5 = exactly what was asked, clean; 3 = recognisable with clear flaws; "
              "1 = wrong or broken), then Copy scores and paste them in chat.")
    return TEMPLATE.replace("{{STATUS}}", status).replace("{{SECTIONS}}", "\n".join(sections)) \
        .replace("{{SAVED}}", saved).replace("{{REVEAL}}", "true" if reveal else "false")


TEMPLATE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>Mesh tools trial: judging</title>
<style>
:root { --bg: #f6f5f1; --panel: #ffffff; --ink: #1d1d1b; --muted: #5d5d57;
        --line: #d9d6cc; --accent: #1f5f8b; --accent-ink: #ffffff; --done: #2e7d4f; }
* { box-sizing: border-box; }
body { margin: 0; font: 15px/1.45 system-ui, sans-serif; background: var(--bg); color: var(--ink); }
header { position: sticky; top: 0; z-index: 2; background: var(--panel); border-bottom: 1px solid var(--line);
         padding: 10px 20px; display: flex; gap: 16px; align-items: center; flex-wrap: wrap; }
header h1 { font-size: 18px; margin: 0; }
header .status { color: var(--muted); flex: 1 1 400px; font-size: 13px; }
button { background: var(--accent); color: var(--accent-ink); border: 0; border-radius: 6px;
         padding: 8px 14px; font: inherit; cursor: pointer; }
#count { font-weight: 600; }
main { padding: 0 20px 40px; max-width: 1500px; margin: 0 auto; }
section { margin-top: 28px; }
h2 { font-size: 17px; border-bottom: 2px solid var(--line); padding-bottom: 4px; }
pre { white-space: pre-wrap; background: var(--panel); border: 1px solid var(--line); padding: 10px; font-size: 13px; }
.hint { color: var(--muted); font-size: 13px; }
.grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(440px, 1fr)); gap: 14px; }
.card { margin: 0; background: var(--panel); border: 1px solid var(--line); border-radius: 8px; padding: 8px; }
.card.scored { border-color: var(--done); }
.card img { width: 100%; display: block; border-radius: 4px; }
figcaption { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; padding-top: 6px; }
figcaption b { font-size: 16px; min-width: 34px; }
.scores label { margin-right: 6px; cursor: pointer; }
.note { flex: 1 1 160px; padding: 4px 6px; border: 1px solid var(--line); border-radius: 4px; font: inherit; }
.who { margin: 6px 0 0; font-weight: 600; }
.why { margin: 2px 0 0; color: var(--muted); font-size: 13px; }
.report { border-collapse: collapse; background: var(--panel); margin-bottom: 10px; font-size: 13px; }
.report th, .report td { border: 1px solid var(--line); padding: 4px 8px; text-align: right; }
.report th:first-child, .report td:first-child { text-align: left; }
#out { width: 100%; height: 90px; display: none; font: 12px monospace; }
</style></head>
<body>
<header>
  <h1>Mesh tools trial</h1>
  <span class="status">{{STATUS}}</span>
  <span id="count"></span>
  <button id="copy" type="button">Copy scores</button>
  <textarea id="out" readonly></textarea>
</header>
<main>
{{SECTIONS}}
</main>
<script>
const REVEAL = {{REVEAL}};
const SAVED = {{SAVED}};
const STORE = "mesh-tools-judge";
const cards = [...document.querySelectorAll(".card")];
// Scores are kept in the browser between visits where it allows storage.
function load() { try { return JSON.parse(localStorage.getItem(STORE) || "{}"); } catch (e) { return {}; } }
function save(data) { try { localStorage.setItem(STORE, JSON.stringify(data)); } catch (e) {} }

function collect() {
  const out = {};
  for (const card of cards) {
    const picked = card.querySelector("input[type=radio]:checked");
    const note = card.querySelector(".note").value.trim();
    if (!picked && !note) continue;
    (out[card.dataset.task] ||= {})[card.dataset.code] =
      { score: picked ? Number(picked.value) : null, note };
  }
  return out;
}
function refresh() {
  let done = 0;
  for (const card of cards) {
    const ok = !!card.querySelector("input[type=radio]:checked");
    card.classList.toggle("scored", ok);
    done += ok;
  }
  document.getElementById("count").textContent = done + " / " + cards.length + " scored";
  if (!REVEAL) save(collect());
}
function restore(data) {
  for (const card of cards) {
    const got = (data[card.dataset.task] || {})[card.dataset.code];
    if (!got) continue;
    if (got.score) card.querySelector(`input[value="${got.score}"]`).checked = true;
    card.querySelector(".note").value = got.note || "";
  }
}
restore(REVEAL ? SAVED : load());
if (REVEAL) cards.forEach(c => c.querySelectorAll("input").forEach(i => i.disabled = true));
document.addEventListener("change", refresh);
document.addEventListener("input", refresh);
document.getElementById("copy").addEventListener("click", async () => {
  const text = JSON.stringify(collect());
  const box = document.getElementById("out");
  box.value = text;
  try {
    await navigator.clipboard.writeText(text);
    document.getElementById("copy").textContent = "Copied: paste it in chat";
  } catch (e) {
    box.style.display = "block"; box.select();
    document.getElementById("copy").textContent = "Copy the text below";
  }
});
refresh();
</script>
</body></html>
"""


def check_scores(dan: dict) -> list[str]:
    """Problems with Dan's pasted scores: unknown tasks or codes, bad scores."""
    problems = []
    for task, got in dan.items():
        if task not in TASK_ORDER:
            problems.append(f"unknown task {task}")
            continue
        known = set(codes(task))
        for code, entry in got.items():
            if code not in known:
                problems.append(f"{task}: unknown sheet {code}")
            elif entry.get("score") not in (1, 2, 3, 4, 5, None):
                problems.append(f"{task} {code}: score {entry.get('score')!r}")
    return problems


def main() -> None:
    if len(sys.argv) < 2 or sys.argv[1] not in ("blind", "reveal"):
        sys.exit(__doc__)
    dan = None
    if sys.argv[1] == "reveal":
        dan = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
        problems = check_scores(dan)
        if problems:
            sys.exit("scores not used:\n  " + "\n  ".join(problems))
    PAGE.write_text(build(dan), encoding="utf-8")
    print(f"wrote {PAGE}")


if __name__ == "__main__":
    main()
