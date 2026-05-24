#!/usr/bin/env python3
"""
Wiring pattern: log_claude_usage inside a subprocess.run() caller.

Before:
    result = subprocess.run(
        ["claude", "-p", prompt, "--model", "claude-sonnet-4-6"],
        capture_output=True, text=True
    )
    output = result.stdout.strip()

After (this file): add --output-format json, parse the envelope, log usage,
return the unwrapped result text. Caller signature is unchanged.

The logger never raises — if logging fails for any reason, the actual Claude
work continues normally.
"""

import json
import subprocess
import sys
from pathlib import Path

# Make the sibling logger importable. Adjust to wherever you keep it.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from log_claude_usage import log_envelope


def call_claude(prompt: str, *, model: str = "claude-sonnet-4-6",
                service: str, subservice: str | None = None,
                timeout: int = 120) -> str:
    """Call `claude -p` and log token usage. Returns the model's text result."""
    result = subprocess.run(
        [
            "claude", "-p", prompt,
            "--model", model,
            "--output-format", "json",   # <-- required so we get a usage envelope
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    raw = result.stdout.strip()
    if result.returncode != 0 or not raw:
        return ""

    try:
        envelope = json.loads(raw)
        log_envelope(envelope, service=service, subservice=subservice, model=model)
        return (envelope.get("result") or raw).strip()
    except json.JSONDecodeError:
        # Older `claude -p` versions, or stderr leakage. Return raw text.
        return raw


if __name__ == "__main__":
    out = call_claude(
        "Summarize this in one sentence: The cat sat on the mat.",
        service="example-script",
        subservice="demo-summary",
    )
    print(out)
