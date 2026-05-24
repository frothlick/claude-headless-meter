#!/usr/bin/env python3
"""
agent-sdk-usage-analysis.py

Diagnostic analysis of a `claude -p` / Agent SDK usage log, designed to answer
the one question that matters for the 2026-06-15 Anthropic billing change:

    Is my Agent SDK cost driven by HOW OFTEN my jobs run, or by HOW MUCH WORK
    each run does?

This matters because, from 2026-06-15, `claude -p`, the Claude Agent SDK,
Claude Code GitHub Actions, and third-party Claude agents stop counting
against your Claude subscription pool. They move to a separately metered
$-credit pool (Pro $20 / Max 5x $100 / Max 20x $200), billed at standard
API rates with no rollover.

The instinctive optimization is "run my timers less often." But for almost
every real workload that triggers Claude conditionally (only when new email
arrives, only when a queue has items, only when a watcher fires), the cadence
of the timer barely affects spend. What matters is:

  - the number of work items processed per period (volume),
  - the tokens per work item (efficiency of the prompt),
  - the model chosen per work item (Opus vs Sonnet vs Haiku).

This tool reads a JSONL usage log (one row per `claude -p` invocation) and
breaks each service's spend into a fixed-per-call component and a variable-
per-token component using a least-squares fit. That decomposition tells you
where the real lever is.

──── Input format ─────────────────────────────────────────────────────────────

Reads `_claude/state/agent-sdk-usage.jsonl` by default, or pass --log PATH.
Each row is one JSON object with at least these fields:

    ts                              ISO-8601 UTC
    service                         caller name (e.g. "email-signal-scanner")
    subservice                      optional sub-tag (e.g. "haiku-triage")
    model                           e.g. "claude-haiku-4-5-20251001"
    input_tokens
    output_tokens
    cache_creation_input_tokens     optional
    cache_read_input_tokens         optional
    total_cost_usd                  optional but strongly preferred
    duration_ms                     optional

The companion helper `lib/log_claude_usage.py` produces this format from the
JSON envelope emitted by `claude -p --output-format json`.

──── Usage ────────────────────────────────────────────────────────────────────

    python3 agent-sdk-usage-analysis.py                  # last 7 days
    python3 agent-sdk-usage-analysis.py --days 30
    python3 agent-sdk-usage-analysis.py --subservices    # break out subservices
    python3 agent-sdk-usage-analysis.py --log /path/to/usage.jsonl

──── What it tells you ───────────────────────────────────────────────────────

For each service:
  - Calls per day (median, range, 14-day sparkline)
  - Tokens per call (median, p90, p99)
  - Linear fit: cost = fixed_per_call + variable_per_token * tokens
  - Volume-vs-frequency verdict: % of cost that is volume-elastic
  - What-if simulator: project monthly cost under three interventions

──── Limitations ─────────────────────────────────────────────────────────────

  - The log only records calls that happened. Timer fires that did no work
    are invisible. That's actually fine for this analysis: empty timer fires
    cost nothing, so they don't affect Agent SDK spend.
  - The linear fit assumes per-call cost is roughly linear in token count.
    For workloads with model-mix (e.g. some calls Haiku, some Opus), run
    with --subservices so the fit is computed per subservice instead.
  - Below ~30 data points, the fit is shown but R² will be low. The raw
    stats are still meaningful.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Log location. Override with --log flag or CLAUDE_HEADLESS_METER_LOG env var.
# Default: ./agent-sdk-usage.jsonl in the current working directory.
DEFAULT_LOG = Path(os.environ.get("CLAUDE_HEADLESS_METER_LOG", "./agent-sdk-usage.jsonl")).expanduser()

# Anthropic public list prices in USD per 1M tokens. Used only when the log
# row lacks total_cost_usd. Update from anthropic.com/pricing if it drifts.
PRICES = {
    "claude-haiku-4-5":  {"in": 1.00,  "out": 5.00},
    "claude-sonnet-4-6": {"in": 3.00,  "out": 15.00},
    "claude-opus-4-6":   {"in": 15.00, "out": 75.00},
    "claude-opus-4-7":   {"in": 15.00, "out": 75.00},
}

SPARK = "▁▂▃▄▅▆▇█"


def base_model(model: str | None) -> str | None:
    if not model:
        return None
    for key in PRICES:
        if model.startswith(key):
            return key
    return None


def estimate_cost(row: dict) -> float:
    if row.get("total_cost_usd") is not None:
        return float(row["total_cost_usd"])
    bm = base_model(row.get("model"))
    if not bm:
        return 0.0
    p = PRICES[bm]
    return (
        (row.get("input_tokens", 0) or 0) * p["in"]
        + (row.get("output_tokens", 0) or 0) * p["out"]
        + (row.get("cache_creation_input_tokens", 0) or 0) * p["in"] * 1.25
        + (row.get("cache_read_input_tokens", 0) or 0) * p["in"] * 0.1
    ) / 1_000_000


def tokens(row: dict) -> int:
    return (
        (row.get("input_tokens", 0) or 0)
        + (row.get("output_tokens", 0) or 0)
        + (row.get("cache_creation_input_tokens", 0) or 0)
        + (row.get("cache_read_input_tokens", 0) or 0)
    )


def sparkline(values: list[float]) -> str:
    if not values:
        return ""
    lo, hi = min(values), max(values)
    if hi == lo:
        return SPARK[len(SPARK) // 2] * len(values)
    return "".join(
        SPARK[min(len(SPARK) - 1, int((v - lo) / (hi - lo) * (len(SPARK) - 1)))]
        for v in values
    )


def percentile(xs: list[float], p: float) -> float:
    if not xs:
        return 0.0
    xs = sorted(xs)
    k = (len(xs) - 1) * p
    f, c = math.floor(k), math.ceil(k)
    if f == c:
        return xs[int(k)]
    return xs[f] + (xs[c] - xs[f]) * (k - f)


def linear_fit(xs: list[float], ys: list[float]) -> tuple[float, float, float]:
    """Return (intercept, slope, r_squared). Falls back to (mean, 0, 0) if degenerate."""
    n = len(xs)
    if n < 2:
        return (statistics.mean(ys) if ys else 0.0, 0.0, 0.0)
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return (my, 0.0, 0.0)
    sxy = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    syy = sum((y - my) ** 2 for y in ys)
    slope = sxy / sxx
    intercept = my - slope * mx
    r2 = 0.0 if syy == 0 else (sxy ** 2) / (sxx * syy)
    return intercept, slope, r2


def fmt_usd(x: float, width: int = 8) -> str:
    if x == 0:
        return f"${'0':>{width}}"
    if abs(x) < 0.01:
        return f"${x:>{width}.6f}"
    if abs(x) < 1:
        return f"${x:>{width}.4f}"
    return f"${x:>{width}.2f}"


def analyse_group(name: str, rows: list[dict], window_days: int, span_days: float) -> None:
    if not rows:
        return
    rows.sort(key=lambda r: r["_ts"])

    # Per-day call buckets
    by_day = defaultdict(int)
    by_day_cost = defaultdict(float)
    for r in rows:
        day = r["_ts"].date().isoformat()
        by_day[day] += 1
        by_day_cost[day] += r["_cost"]

    daily_calls = list(by_day.values())
    daily_costs = list(by_day_cost.values())
    spark_days = sorted(by_day.keys())[-14:]
    spark = sparkline([by_day[d] for d in spark_days])

    # Token + cost stats
    tok_list = [r["_tokens"] for r in rows if r["_tokens"] > 0]
    cost_list = [r["_cost"] for r in rows]
    total_cost = sum(cost_list)
    monthly_proj = total_cost * (30.0 / max(span_days, 1.0))

    intercept, slope, r2 = linear_fit(tok_list, cost_list[: len(tok_list)])
    intercept = max(intercept, 0.0)  # negative intercept is a fit artefact

    mean_tok = statistics.mean(tok_list) if tok_list else 0
    fixed_share = (intercept * len(cost_list)) / total_cost if total_cost > 0 else 0.0
    variable_share = 1.0 - fixed_share
    fixed_share = max(0.0, min(1.0, fixed_share))
    variable_share = max(0.0, min(1.0, variable_share))

    print(f"\n━━━ {name} ━━━")
    print(f"  {len(rows)} calls over {span_days:.1f} days "
          f"→ projected monthly cost {fmt_usd(monthly_proj)}")
    print(f"  calls/day:   median {int(statistics.median(daily_calls))}   "
          f"range {min(daily_calls)}–{max(daily_calls)}   "
          f"last 14d {spark}")
    if tok_list:
        print(f"  tokens/call: median {int(statistics.median(tok_list)):,}   "
              f"p90 {int(percentile(tok_list, 0.90)):,}   "
              f"p99 {int(percentile(tok_list, 0.99)):,}")
    print(f"  cost model:  fixed/call ≈ {fmt_usd(intercept)}   "
          f"variable/1k tok ≈ {fmt_usd(slope * 1000)}   "
          f"R² {r2:.2f}")
    print(f"  spend mix:   {variable_share * 100:>5.1f}% volume-driven   "
          f"{fixed_share * 100:>5.1f}% fixed-per-call")

    verdict = (
        "volume-driven"
        if variable_share > 0.80
        else ("mixed" if variable_share > 0.50 else "frequency-driven")
    )
    print(f"  verdict:     {verdict.upper()}")
    if verdict == "volume-driven":
        print("    → Cutting timer cadence saves almost nothing. "
              "Real levers: filter what you send to Claude, shrink prompts, "
              "or downgrade model on cheap items.")
    elif verdict == "frequency-driven":
        print("    → Per-call overhead dominates. "
              "Halving timer cadence ≈ halves cost. "
              "Batching multiple items per call would help further.")
    else:
        print("    → Both knobs help. Try volume reduction first "
              "(higher leverage, no latency cost).")

    # What-if simulator
    base = monthly_proj
    sim_half_freq = intercept * (len(cost_list) / 2) * (30.0 / span_days) + \
        slope * sum(tok_list) * (30.0 / span_days)
    sim_half_vol = base * 0.5 + intercept * len(cost_list) * 0.5 * (30.0 / span_days)
    sim_shrink_prompt = intercept * len(cost_list) * (30.0 / span_days) + \
        slope * sum(tok_list) * 0.8 * (30.0 / span_days)

    def delta(sim: float) -> str:
        pct = (sim / base - 1) * 100 if base > 0 else 0
        return f"({pct:+.1f}%)"
    print(f"  what-if (projected $/month, − = cheaper):")
    print(f"    baseline                              {fmt_usd(base)}")
    print(f"    halve timer cadence                   {fmt_usd(sim_half_freq)}   "
          f"{delta(sim_half_freq)}")
    print(f"    halve work volume                     {fmt_usd(sim_half_vol)}   "
          f"{delta(sim_half_vol)}")
    print(f"    shrink prompts by 20%                 {fmt_usd(sim_shrink_prompt)}   "
          f"{delta(sim_shrink_prompt)}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--log", type=Path, default=DEFAULT_LOG)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--subservices", action="store_true",
                    help="Analyse each subservice separately. Recommended when a "
                         "single service mixes models or prompt types.")
    args = ap.parse_args()

    if not args.log.exists():
        print(f"No usage log at {args.log}")
        print("Pipe your `claude -p --output-format json` output through "
              "lib/log_claude_usage.py first.")
        return 1

    cutoff = datetime.now(timezone.utc) - timedelta(days=args.days)
    rows_by_key: dict[str, list[dict]] = defaultdict(list)
    earliest = None
    total = 0
    kept = 0

    with args.log.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            total += 1
            try:
                row = json.loads(line)
                row["_ts"] = datetime.fromisoformat(row["ts"])
            except (json.JSONDecodeError, KeyError, ValueError):
                continue
            if row["_ts"] < cutoff:
                continue
            kept += 1
            if earliest is None or row["_ts"] < earliest:
                earliest = row["_ts"]
            row["_cost"] = estimate_cost(row)
            row["_tokens"] = tokens(row)
            service = row.get("service") or "(unknown)"
            key = f"{service}  ›  {row.get('subservice') or '-'}" if args.subservices else service
            rows_by_key[key].append(row)

    print(f"Agent SDK usage analysis")
    print(f"  log:       {args.log}")
    print(f"  window:    last {args.days} days   "
          f"(rows in window: {kept}/{total})")
    if not kept:
        print("\nNo data in window.")
        return 0
    span_days = max((datetime.now(timezone.utc) - earliest).total_seconds() / 86400, 1.0)
    print(f"  observed:  {span_days:.1f} days of data\n")

    for key in sorted(rows_by_key, key=lambda k: -sum(r["_cost"] for r in rows_by_key[k])):
        analyse_group(key, rows_by_key[key], args.days, span_days)

    print()
    print("Agent SDK credit caps (effective 2026-06-15):")
    print("  Pro       $20/month     Max 5x   $100/month     Max 20x  $200/month")
    print("  Overage billed at standard API rates. Credits do not roll over.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
