#!/usr/bin/env bash
# Serialize via the shared workflow concurrency group. Refuse to rewrite
# immutable v2 evidence or to publish a newly issued forecast after its open.
set -euo pipefail
git config user.name 'github-actions[bot]'
git config user.email '41898282+github-actions[bot]@users.noreply.github.com'
test ! -f docs/warmstart_forward_status.json || git add docs/warmstart_forward_status.json
test ! -d storage/prospective/v2 || git add storage/prospective/v2
if git diff --cached --quiet; then exit 0; fi
if ! git diff --cached --quiet --diff-filter=MD -- storage/prospective/v2; then
  echo 'Immutable v2 evidence was modified or deleted; refusing commit' >&2
  exit 1
fi
new_forecasts=$(git diff --cached --name-only --diff-filter=A -- storage/prospective/v2/forecasts)
check_deadline() {
  python - $new_forecasts <<'PY'
import datetime as dt,json,sys
from zoneinfo import ZoneInfo
from pathlib import Path
for name in sys.argv[1:]:
    p=json.loads(Path(name).read_text())
    open_at=dt.datetime.fromisoformat(p['next_session']+'T09:00:00').replace(tzinfo=ZoneInfo('Asia/Taipei'))
    assert dt.datetime.now(dt.timezone.utc)<open_at, 'refusing post-open publication of a new forecast'
PY
}
check_deadline
git commit -m 'Persist warm-start forward evidence [skip ci]'
for attempt in 1 2 3; do
  git fetch origin main
  git rebase origin/main
  check_deadline
  if git push origin HEAD:main; then exit 0; fi
  sleep $((attempt * 2))
done
echo 'Failed to persist forward evidence without rewriting history' >&2
exit 1
