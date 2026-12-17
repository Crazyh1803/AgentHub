"""Speed and token numbers for one trial run, from Claude's stream-json.

Pure functions, so they can be tested without running anything.

Tokens are split in two at the moment the first expected output file
appeared on disk (the runner notes that time while it reads the stream):
  create = every assistant message that arrived before it
  verify = every assistant message after it (inspecting, fixing, re-export)
A run that never wrote an output counts everything as create.

Cost: the stream gives only the run's total. Its split is an estimate,
weighting each token kind by Anthropic's usual price ratios to input tokens.
"""

import json

KINDS = ("input", "output", "cache_write", "cache_read")
USAGE_KEYS = {"input": "input_tokens", "output": "output_tokens",
              "cache_write": "cache_creation_input_tokens", "cache_read": "cache_read_input_tokens"}
PRICE_RATIO = {"input": 1.0, "output": 5.0, "cache_write": 1.25, "cache_read": 0.1}


def empty() -> dict:
    return {k: 0 for k in KINDS}


def messages(events: list[tuple[float, dict]]) -> list[tuple[float, dict]]:
    """(arrival seconds, usage) per assistant message. One message can come as
    several events (one per content block) with the same id: the first
    arrival time is kept, the last usage wins."""
    first: dict[str, float] = {}
    usage: dict[str, dict] = {}
    for t, event in events:
        if event.get("type") != "assistant":
            continue
        message = event.get("message") or {}
        key = message.get("id") or f"anon-{len(first)}"
        first.setdefault(key, t)
        if message.get("usage"):
            usage[key] = message["usage"]
    return [(first[k], usage.get(k, {})) for k in first]


def split_tokens(events: list[tuple[float, dict]], split_at: float | None) -> dict:
    """{"create": {...}, "verify": {...}} token counts by kind."""
    out = {"create": empty(), "verify": empty()}
    for t, usage in messages(events):
        phase = "verify" if split_at is not None and t >= split_at else "create"
        for kind, key in USAGE_KEYS.items():
            out[phase][kind] += int(usage.get(key) or 0)
    return out


def weighted(tokens: dict) -> float:
    return sum(tokens[k] * PRICE_RATIO[k] for k in KINDS)


def split_cost(total: float | None, tokens: dict) -> dict:
    """The run's total cost shared between create and verify by weighted tokens."""
    if not total:
        return {"create": None, "verify": None}
    w_create, w_verify = weighted(tokens["create"]), weighted(tokens["verify"])
    whole = w_create + w_verify
    if whole <= 0:
        return {"create": total, "verify": 0.0}
    return {"create": round(total * w_create / whole, 5), "verify": round(total * w_verify / whole, 5)}


def result_event(events: list[tuple[float, dict]]) -> dict:
    for _, event in reversed(events):
        if event.get("type") == "result":
            return event
    return {}


def tool_totals(log_lines: list[str]) -> dict:
    """Sum of the shim's tool log: run seconds, lock-wait seconds, calls, failures."""
    calls = [json.loads(line) for line in log_lines if line.strip()]
    return {"tool_s": round(sum(c["seconds"] for c in calls), 3),
            "tool_wait_s": round(sum(c.get("waited_s", 0) for c in calls), 3),
            "tool_calls": len(calls),
            "tool_failures": sum(1 for c in calls if c.get("rc"))}


def summarize(events: list[tuple[float, dict]], split_at: float | None, wall_s: float,
              log_lines: list[str]) -> dict:
    result = result_event(events)
    tokens = split_tokens(events, split_at)
    cost = result.get("total_cost_usd")
    return {"finished": bool(result) and not result.get("is_error"),
            "stop_reason": result.get("subtype", "no result"),
            "turns": result.get("num_turns"),
            "wall_s": round(wall_s, 2),
            "model_s": round((result.get("duration_api_ms") or 0) / 1000, 2),
            "first_output_s": None if split_at is None else round(split_at, 2),
            **tool_totals(log_lines),
            "tokens": tokens,
            "tokens_total": {p: sum(tokens[p].values()) for p in ("create", "verify")},
            "cost_usd": cost,
            "cost_split_est": split_cost(cost, tokens)}
