#!/usr/bin/env python3
"""
Read _claude/state/agent-sdk-usage.jsonl and report what each `claude -p`
caller is actually spending.

Why: from 2026-06-15, `claude -p` moves to a separately metered $-credit pool
(Pro $20 / Max5x $100 / Max20x $200, billed at standard API rates, no rollover).
This report turns the raw usage log into the decision input you need: which
jobs to keep on the pool, which to move to a capped API key, which to rewrite.

Usage:
    python3 _claude/scripts/agent-sdk-cost-report.py          # last 7 days
    python3 _claude/scripts/agent-sdk-cost-report.py --days 30
    python3 _claude/scripts/agent-sdk-cost-report.py --subservices

The script projects a monthly cost by taking spend in the window and scaling
to 30 days. It uses the `total_cost_usd` field emitted by `claude -p` when
available; otherwise it estimates from token counts and a small built-in
price table (refresh from anthropic.com/pricing if it drifts).
"""

from __future__ import annotations

import argparse
import json
import os
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Log location. Override with CLAUDE_HEADLESS_METER_LOG env var, or --log flag below.
# Default: ./agent-sdk-usage.jsonl in the current working directory.
LOG_PATH = Path(os.environ.get("CLAUDE_HEADLESS_METER_LOG", "./agent-sdk-usage.jsonl")).expanduser()

# Prices in USD per 1M tokens. Update from anthropic.com/pricing if needed.
# Cache writes priced at 1.25x base input; cache reads at 0.1x base input.
PRICES = {
    "claude-haiku-4-5":  {"in": 1.00,  "out": 5.00},
    "claude-sonnet-4-6": {"in": 3.00,  "out": 15.00},
    "claude-opus-4-6":   {"in": 15.00, "out": 75.00},
    "claude-opus-4-7":   {"in": 15.00, "out": 75.00},
}


def base_model(model: str | None) -> str | None:
    if not model:
        return None
    for key in PRICES:
        if model.startswith(key):
            return key
    return None


def estimate_cost(row: dict) -> float:
    """Use total_cost_usd if present; else estimate from tokens + price table."""
    if row.get("total_cost_usd") is not None:
        return float(row["total_cost_usd"])
    bm = base_model(row.get("model"))
    if not bm:
        return 0.0
    p = PRICES[bm]
    inp = row.get("input_tokens") or 0
    out = row.get("output_tokens") or 0
    cwrite = row.get("cache_creation_input_tokens") or 0
    cread = row.get("cache_read_input_tokens") or 0
    return (
        (inp * p["in"] +
         out * p["out"] +
         cwrite * p["in"] * 1.25 +
         cread * p["in"] * 0.1) / 1_000_000
    )


def fmt_usd(x: float) -> str:
    return f"${x:>8.4f}" if x < 1 else f"${x:>8.2f}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--days", type=int, default=7, help="Window for reporting (default 7)")
    ap.add_argument("--subservices", action="store_true",
                    help="Break out per-subservice within each service")
    ap.add_argument("--log", type=Path, default=LOG_PATH,
                    help="Path to the JSONL log (default: $CLAUDE_HEADLESS_METER_LOG or ./agent-sdk-usage.jsonl)")
    args = ap.parse_args()
    log_path = args.log

    if not log_path.exists():
        print(f"No usage log yet at {log_path}")
        print("Run the instrumented scripts first; rows are appended on each claude -p call.")
        return 0

    cutoff = datetime.now(timezone.utc) - timedelta(days=args.days)
    by_service: dict[str, dict] = defaultdict(lambda: {
        "calls": 0, "in": 0, "out": 0, "cache_w": 0, "cache_r": 0, "cost": 0.0,
        "models": set(), "subs": defaultdict(lambda: {"calls": 0, "cost": 0.0}),
    })
    total_rows = 0
    earliest_in_window = None

    with log_path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            total_rows += 1
            try:
                ts = datetime.fromisoformat(row["ts"])
            except (KeyError, ValueError):
                continue
            if ts < cutoff:
                continue
            if earliest_in_window is None or ts < earliest_in_window:
                earliest_in_window = ts
            s = by_service[row.get("service") or "(unknown)"]
            s["calls"] += 1
            s["in"] += row.get("input_tokens") or 0
            s["out"] += row.get("output_tokens") or 0
            s["cache_w"] += row.get("cache_creation_input_tokens") or 0
            s["cache_r"] += row.get("cache_read_input_tokens") or 0
            cost = estimate_cost(row)
            s["cost"] += cost
            if row.get("model"):
                s["models"].add(row["model"])
            sub_key = row.get("subservice") or "-"
            s["subs"][sub_key]["calls"] += 1
            s["subs"][sub_key]["cost"] += cost

    if not by_service:
        print(f"No rows in the last {args.days} days. Total rows in log: {total_rows}")
        return 0

    # Scale to monthly projection based on actual window span (not just --days,
    # which could exceed how long the log has existed).
    span_days = max(
        (datetime.now(timezone.utc) - earliest_in_window).total_seconds() / 86400, 1.0
    )
    scale = 30.0 / span_days

    print(f"Agent SDK usage report — window: last {args.days} days "
          f"(actual span observed: {span_days:.1f} days)")
    print(f"Log: {log_path}")
    print()
    print(f"{'service':<28} {'calls':>7} {'in_tok':>10} {'out_tok':>10} "
          f"{'cost_window':>13} {'~cost/month':>13}")
    print("-" * 86)

    totals = {"calls": 0, "in": 0, "out": 0, "cost": 0.0}
    for name, s in sorted(by_service.items(), key=lambda kv: -kv[1]["cost"]):
        proj = s["cost"] * scale
        print(f"{name:<28} {s['calls']:>7} {s['in']:>10} {s['out']:>10} "
              f"{fmt_usd(s['cost']):>13} {fmt_usd(proj):>13}")
        totals["calls"] += s["calls"]
        totals["in"] += s["in"]
        totals["out"] += s["out"]
        totals["cost"] += s["cost"]
        if args.subservices and len(s["subs"]) > 1:
            for sub_name, sub in sorted(s["subs"].items(), key=lambda kv: -kv[1]["cost"]):
                sub_proj = sub["cost"] * scale
                print(f"  └─ {sub_name:<22} {sub['calls']:>7} {'':>10} {'':>10} "
                      f"{fmt_usd(sub['cost']):>13} {fmt_usd(sub_proj):>13}")

    print("-" * 86)
    proj_total = totals["cost"] * scale
    print(f"{'TOTAL':<28} {totals['calls']:>7} {totals['in']:>10} {totals['out']:>10} "
          f"{fmt_usd(totals['cost']):>13} {fmt_usd(proj_total):>13}")
    print()
    print(f"Projected monthly Agent SDK spend: {fmt_usd(proj_total)}")
    print("Plan credit caps:  Pro $20  /  Max 5x $100  /  Max 20x $200  (no rollover)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
