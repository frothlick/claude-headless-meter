#!/usr/bin/env python3
"""
Append one JSONL row per `claude -p` invocation to track token usage and cost.

Why: from 2026-06-15, `claude -p` and the Agent SDK move off the Claude
subscription pool and onto a separately metered $-credit pool (Pro $20 /
Max5x $100 / Max20x $200, billed at standard API rates, no rollover).
Knowing real per-script spend is the prerequisite for deciding which jobs
stay on the credit pool, which move to a capped API key, and which get
rewritten.

Usage (pipeline form, drop-in for shell):

    CLAUDE_OUTPUT=$(claude -p --output-format json ... \
        | python3 _claude/scripts/lib/log_claude_usage.py --service puf-spam-scan)

The script reads the claude-p JSON envelope from stdin, appends a row to
_claude/state/agent-sdk-usage.jsonl, and re-emits the envelope unchanged
to stdout so it stays usable in pipelines.

Library form (for Python callers):

    from log_claude_usage import log_envelope
    log_envelope(envelope_dict, service="email-signal-scanner",
                 model="claude-haiku-4-5-20251001", subservice="haiku-triage")

Fields logged:
  ts                    ISO timestamp (UTC)
  service               caller name (--service flag, required)
  subservice            optional finer-grained tag (--subservice)
  host                  $HOSTNAME, useful since vault is multi-host
  model                 from envelope or --model flag
  input_tokens
  output_tokens
  cache_creation_input_tokens
  cache_read_input_tokens
  total_cost_usd        from envelope, if present
  duration_ms           from envelope, if present
  num_turns             from envelope, if present
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import sys
from datetime import datetime, timezone
from pathlib import Path

# Log location. Override with CLAUDE_HEADLESS_METER_LOG env var.
# Default: ./agent-sdk-usage.jsonl in the current working directory.
LOG_PATH = Path(os.environ.get("CLAUDE_HEADLESS_METER_LOG", "./agent-sdk-usage.jsonl")).expanduser()


def log_envelope(envelope: dict, *, service: str, subservice: str | None = None,
                 model: str | None = None) -> None:
    """Append one usage row. Silent on any failure (logging must never break callers)."""
    try:
        usage = (envelope or {}).get("usage") or {}
        row = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "service": service,
            "subservice": subservice,
            "host": socket.gethostname(),
            "model": envelope.get("model") or model,
            "input_tokens": usage.get("input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "cache_creation_input_tokens": usage.get("cache_creation_input_tokens"),
            "cache_read_input_tokens": usage.get("cache_read_input_tokens"),
            "total_cost_usd": envelope.get("total_cost_usd"),
            "duration_ms": envelope.get("duration_ms"),
            "num_turns": envelope.get("num_turns"),
            "is_error": envelope.get("is_error"),
        }
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception as e:
        print(f"[log_claude_usage] non-fatal: {e}", file=sys.stderr)


def _main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--service", required=True, help="Caller name, e.g. email-signal-scanner")
    ap.add_argument("--subservice", default=None)
    ap.add_argument("--model", default=None, help="Fallback if envelope omits it")
    ap.add_argument("--quiet", action="store_true",
                    help="Do not re-emit stdin to stdout (for non-pipeline callers)")
    args = ap.parse_args()

    raw = sys.stdin.read()
    if not args.quiet:
        sys.stdout.write(raw)

    if not raw.strip():
        return 0

    try:
        envelope = json.loads(raw)
    except json.JSONDecodeError:
        print("[log_claude_usage] stdin was not JSON, nothing logged", file=sys.stderr)
        return 0

    log_envelope(envelope, service=args.service, subservice=args.subservice, model=args.model)
    return 0


if __name__ == "__main__":
    sys.exit(_main())
