#!/usr/bin/env bash
set -euo pipefail

# Check the public heartbeat so a failed publish cannot look healthy.
page=https://ethanmiller7.github.io/mental-models/data/refresh.json
case "${1:-}" in
  '') max_age=$((15 * 60)); wait_budget=0 ;;
  --follow-up)
    # Allow time for the next run to build and deploy the slate.
    max_age=$((11 * 60)); wait_budget=$((16 * 60)) ;;
  *) echo 'Unknown refresh watchdog mode.' >&2; exit 2 ;;
esac
deadline=$(( $(date -u +%s) + wait_budget ))
requests=0

while true; do
  now=$(date -u +%s)
  if started=$(curl --fail --silent --show-error --max-time 12 \
      -H 'Cache-Control: no-cache' "$page?check=$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT-$now" |
      jq -er 'select(.schema == 1 and (.checked_at | type == "string")) | .started_at') &&
      start_epoch=$(date -u -d "$started" +%s) &&
      (( now >= start_epoch && now - start_epoch < max_age )); then
    if (( wait_budget == 0 )); then
      echo 'The last published broad refresh started less than 15 minutes ago.'
      exit 0
    fi
    if (( requests > 0 )); then
      echo 'The catch-up refresh reached the public feed.'
      exit 0
    fi
    delay=$((start_epoch + max_age - now))
  else
    # Both refresh triggers defer to the serialized publisher while a run is active.
    active=$(gh api --method GET "repos/$GITHUB_REPOSITORY/actions/workflows/autopilot.yml/runs" \
      -f branch="$GITHUB_REF_NAME" -F per_page=20 --jq '.workflow_runs | any(.status != "completed")')
    if [[ "$active" == false ]]; then
      if (( requests == 2 )); then
        echo 'Refresh follow-up used both catch-up attempts.'
        exit 0
      fi
      gh workflow run autopilot.yml --repo "$GITHUB_REPOSITORY" --ref "$GITHUB_REF_NAME" -f stage=refresh
      echo 'The published broad refresh was due. Requested a catch-up run.'
      if (( wait_budget == 0 )); then
        exit 0
      fi
      requests=$((requests + 1))
      # Let GitHub record the new run and allow for Pages cache propagation.
      delay=60
    elif [[ "$active" != true ]]; then
      echo 'Could not verify Autopilot run status.' >&2
      exit 1
    else
      if (( wait_budget == 0 )); then
        echo 'Autopilot already has a run in flight.'
        exit 0
      fi
      delay=30
    fi
  fi
  if (( now + delay > deadline )); then
    echo 'Refresh follow-up reached its time limit.'
    exit 0
  fi
  echo "Checking the published refresh again in $delay seconds."
  sleep "$delay"
done
