#!/usr/bin/env bash
set -euo pipefail

# Check the public heartbeat so a failed publish cannot look healthy.
page=https://ethanmiller7.github.io/mental-models/data/refresh.json
now=$(date -u +%s)
if started=$(curl --fail --silent --show-error --max-time 12 \
    -H 'Cache-Control: no-cache' "$page?check=$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT" |
    jq -er 'select(.schema == 1 and (.checked_at | type == "string")) | .started_at') &&
    start_epoch=$(date -u -d "$started" +%s) &&
    (( now >= start_epoch && now - start_epoch < 15 * 60 )); then
  echo "The last published broad refresh started less than 15 minutes ago."
  exit 0
fi

# Autopilot serializes ledger updates. Leave an in-flight or queued run to finish.
active=$(gh api --method GET "repos/$GITHUB_REPOSITORY/actions/workflows/autopilot.yml/runs" \
  -f branch="$GITHUB_REF_NAME" -F per_page=20 --jq '.workflow_runs | any(.status != "completed")')
if [[ "$active" == true ]]; then
  echo "Autopilot already has a run in flight."
  exit 0
fi

gh workflow run autopilot.yml --repo "$GITHUB_REPOSITORY" --ref "$GITHUB_REF_NAME" -f stage=refresh
echo "The published broad refresh was overdue. Requested a catch-up run."
