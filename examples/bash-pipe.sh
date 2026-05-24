#!/bin/bash
# Wiring pattern: log_claude_usage in a bash pipeline.
#
# Before:
#   OUTPUT=$(claude -p "$PROMPT" --model claude-haiku-4-5-20251001 --output-format json)
#
# After: pipe the JSON envelope through log_claude_usage.py before consuming
# it. The logger re-emits stdin to stdout so $OUTPUT still gets the envelope.
#
# Tag each invocation with --service (caller name) and --subservice (optional
# finer label, e.g. which batch or which prompt template).
#
# Set CLAUDE_HEADLESS_METER_LOG to choose where the log file goes. Default
# is ./agent-sdk-usage.jsonl next to the script.

set -euo pipefail

PROMPT="${1:-Summarize this in one sentence: The cat sat on the mat.}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export CLAUDE_HEADLESS_METER_LOG="${CLAUDE_HEADLESS_METER_LOG:-${SCRIPT_DIR}/agent-sdk-usage.jsonl}"

OUTPUT=$(claude -p "$PROMPT" \
    --model claude-haiku-4-5-20251001 \
    --output-format json \
    | python3 "${SCRIPT_DIR}/log_claude_usage.py" \
        --service example-bash-script \
        --subservice demo-summary \
        --model claude-haiku-4-5-20251001)

# $OUTPUT now contains the full JSON envelope. Extract the result field:
RESULT=$(echo "$OUTPUT" | python3 -c "import sys, json; print(json.load(sys.stdin).get('result', ''))")
echo "$RESULT"
