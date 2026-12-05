#!/usr/bin/env bash
# Deploy with automatic rollback (brief Figure 7).
#   scripts/deploy.sh            deploy the current commit
# Images are tagged with the commit. The tag that was running is saved first; if the smoke test fails
# after the new images start, the previous tag is started again.
set -euo pipefail
cd "$(dirname "$0")/.."
STATE=.deploy/current_tag
mkdir -p .deploy
NEW=$(git rev-parse --short HEAD 2>/dev/null || echo dev)
PREV=$(cat "$STATE" 2>/dev/null || echo "")

echo "deploy: $PREV -> $NEW"
GIT_SHA=$NEW docker compose build
GIT_SHA=$NEW docker compose up -d --wait || true
docker compose restart gateway >/dev/null

if scripts/smoke.sh; then
  echo "$NEW" > "$STATE"
  echo "deploy: $NEW is live"
  exit 0
fi

echo "deploy: smoke test FAILED for $NEW"
if [ -n "$PREV" ]; then
  echo "deploy: rolling back to $PREV"
  GIT_SHA=$PREV docker compose up -d --wait --no-build
  docker compose restart gateway >/dev/null
  scripts/smoke.sh && echo "deploy: rolled back to $PREV"
else
  echo "deploy: no previous tag recorded, nothing to roll back to"
fi
exit 1
