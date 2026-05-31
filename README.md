---
title: "Readme"
type: note
created: 2026-05-23
---
# claude-headless-meter

Three small Python tools to measure what your unattended Claude workloads actually cost, so you can decide what to do before the **2026-06-15** Anthropic Agent SDK billing change.

> On 2026-06-15, `claude -p`, the Claude Agent SDK, Claude Code GitHub Actions, and third-party Claude agents stop counting against your Claude Code subscription pool. They move to a separately metered USD credit pool (Pro $20, Max 5x $100, Max 20x $200), billed at standard API rates, with no rollover.

The instinct is "I should run my timers less often." For most real workloads that does nothing. The right lever depends on whether your spend is driven by per-call overhead or per-item token volume, and you cannot tell which without measuring.

This toolkit is the measurement. There's also an in-browser check at [wipf.com/headless-claude-billing-prep](https://www.wipf.com/headless-claude-billing-prep/): drop your usage log in, it computes per-service cost and recommends which lever to pull first.

## Example output

![Example agent-sdk-usage-analysis.py output, anonymised: three services classified as volume-driven or frequency-driven, with a projected total of $126.60/month against the new credit caps](sample-output.png)

Each service is classified **volume-driven** or **frequency-driven**, so you pull the right lever instead of guessing. The projected monthly total is compared against the new Agent SDK credit caps. (Service and host names anonymised.)

## What's in here

| File | Purpose |
|---|---|
| `log_claude_usage.py` | Append one JSONL row per `claude -p` invocation. Drop-in, silent on failure. |
| `agent-sdk-cost-report.py` | Per-service totals and a projected monthly cost from your log. |
| `agent-sdk-usage-analysis.py` | Frequency-vs-volume decomposition with a what-if simulator. The diagnostic tool. |
| `examples/` | Wiring patterns for Python `subprocess`, bash pipes, and GitHub Actions. |

No exotic dependencies. Pure Python stdlib. Works with any `claude -p` invocation that emits `--output-format json`.

## 5-minute quickstart

**1. Add `--output-format json` to your `claude -p` invocation** (if not already there), pipe the output through `log_claude_usage.py`, tag each call with a `service` and `subservice`:

```bash
OUTPUT=$(claude -p "$PROMPT" \
    --model claude-sonnet-4-6 \
    --output-format json \
    | python3 log_claude_usage.py \
        --service my-script \
        --subservice main-loop \
        --model claude-sonnet-4-6)
```

The logger re-emits stdin to stdout, so it's transparent in pipelines. Logs are appended to `./agent-sdk-usage.jsonl` by default. Override with `CLAUDE_HEADLESS_METER_LOG=/path/to/log.jsonl`.

**2. Wait ~7 days** so a meaningful distribution accumulates.

**3. See where your money actually goes:**

```bash
python3 agent-sdk-cost-report.py --days 7 --subservices
```

Output: per-service totals, projected monthly cost, plan caps for comparison.

**4. Diagnose what's actually driving the cost:**

```bash
python3 agent-sdk-usage-analysis.py --days 7 --subservices
```

Output for each service:
- Calls per day distribution with a 14-day sparkline
- Tokens per call (median, p90, p99)
- Linear fit `cost = fixed_per_call + variable_per_token × tokens`
- Volume-vs-frequency verdict ("VOLUME-DRIVEN" / "FREQUENCY-DRIVEN" / "MIXED")
- What-if simulator: project monthly cost under three interventions

The verdict tells you which lever applies. If your spend is volume-driven, halving timer cadence does nothing — the lever is volume filtering, model choice, or prompt restructure. If it's frequency-driven, batching multiple items per call helps directly.

## Wiring patterns

See `examples/` for copy-paste-ready snippets:

- [`examples/python-subprocess.py`](examples/python-subprocess.py) — `subprocess.run()` callers
- [`examples/bash-pipe.sh`](examples/bash-pipe.sh) — shell pipelines
- [`examples/github-actions-step.yml`](examples/github-actions-step.yml) — GitHub Actions Claude Code workflows

## Use it as a Python library

`log_claude_usage.py` also exposes a `log_envelope()` function for in-process callers:

```python
from log_claude_usage import log_envelope

raw = subprocess.run(["claude", "-p", prompt,
                      "--model", "claude-sonnet-4-6",
                      "--output-format", "json"],
                     capture_output=True, text=True).stdout

import json
log_envelope(json.loads(raw),
             service="my-script",
             subservice="summarize",
             model="claude-sonnet-4-6")
```

## What gets logged per row

```jsonl
{"ts": "2026-05-24T08:15:32+00:00", "service": "email-classifier", "subservice": "haiku-triage", "host": "fomohengst", "model": "claude-haiku-4-5-20251001", "input_tokens": 1240, "output_tokens": 180, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "total_cost_usd": 0.00215, "duration_ms": 1820, "num_turns": 1, "is_error": null}
```

The reporter uses `total_cost_usd` from the envelope when present (authoritative). When absent (e.g., on a `claude -p` version that doesn't emit it), the reporter falls back to a built-in price table — update that table in `agent-sdk-usage-analysis.py` if Anthropic pricing drifts.

## What this does NOT measure

- `claude --channels` (always-on plugin listeners) — there is no JSON envelope to capture.
- Interactive Claude Code in your terminal — already on your subscription pool, not affected by the 2026-06-15 change.
- Bare `api.anthropic.com` calls with your own API key — already metered via the Anthropic console.

## License

MIT. Use it, fork it, ship it in your product, no attribution required (though appreciated).

## Background

Built by [Alexander Wipf](https://www.wipf.com/) after instrumenting his own production `claude -p` scripts on a home server to find out which would actually hurt under the new billing structure. The full writeup with worked examples lives at [wipf.com/headless-claude-billing-prep](https://www.wipf.com/headless-claude-billing-prep/).

Issues and PRs welcome.
