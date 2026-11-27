#!/usr/bin/env bash
# Bounty Sentinel demo: (1) one full unattended run, (2) kill switch stopping a second run.
set -e
cd "$(dirname "$0")"
rm -f STOP output/state.json

echo "=== RUN 1: unattended (mock sources, no human input) ==="
python3 src/sentinel.py --mock
echo
echo "--- output/digest.md ---"
cat output/digest.md
echo
echo "--- output/status.json ---"
cat output/status.json

echo
echo "=== RUN 2: kill switch (STOP file created mid-run) ==="
rm -f output/state.json
SENTINEL_MAX_CYCLES=10 SENTINEL_CYCLE_DELAY=3 python3 src/sentinel.py --mock &
AGENT_PID=$!
sleep 1
touch STOP
wait $AGENT_PID || true
rm -f STOP
echo "Agent stopped by kill switch. See traces/ for the full audit trail."
