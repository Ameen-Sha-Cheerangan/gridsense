#!/usr/bin/env bash
# Smoke test: every service answers /health and /ready through the stack. Exit 1 on the first failure.
# Usage: scripts/smoke.sh [gateway-url]
set -u
BASE="${1:-http://localhost:8080}"
fail=0
check() {  # name url
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "$2")
  if [ "$code" = "200" ]; then echo "ok    $1"; else echo "FAIL  $1 ($code)"; fail=1; fi
}
check gateway "$BASE/health"
for svc in platform-api anomaly-api forecast-api knowledge-api agent-api; do
  for probe in health ready; do
    code=$(docker compose exec -T "$svc" python -c "import urllib.request as u,sys; sys.stdout.write(str(u.urlopen('http://localhost:8000/$probe').status))" 2>/dev/null)
    if [ "$code" = "200" ]; then echo "ok    $svc /$probe"; else echo "FAIL  $svc /$probe"; fail=1; fi
  done
done
exit $fail
