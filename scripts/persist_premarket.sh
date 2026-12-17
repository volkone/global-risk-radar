#!/usr/bin/env bash
# All radar/capture workflows share the same concurrency group. Only append
# successful premarket records, and refuse to publish a new one after open.
set -euo pipefail
git config user.name 'github-actions[bot]'
git config user.email '41898282+github-actions[bot]@users.noreply.github.com'
if test -f docs/taiwan_premarket_status.json; then git add docs/taiwan_premarket_status.json; fi
if test -d storage/premarket/records; then git add storage/premarket/records; fi
emit() { if test -n "${GITHUB_OUTPUT:-}"; then echo "changed=$1" >> "$GITHUB_OUTPUT"; fi; }
if git diff --cached --quiet; then emit false; exit 0; fi
if ! git diff --cached --quiet --diff-filter=MD -- storage/premarket/records; then
  echo 'Refusing to modify immutable premarket records' >&2
  exit 1
fi
new_records=$(git diff --cached --name-only --diff-filter=A -- storage/premarket/records)
check_deadlines() {
  python - $new_records <<'PY'
import datetime as dt,json,sys
from pathlib import Path
for file in sys.argv[1:]:
    record=json.loads(Path(file).read_text())
    assert dt.datetime.now(dt.timezone.utc)<dt.datetime.fromisoformat(record['target_open_taipei']), 'premarket open passed; refusing late publication'
PY
}
check_deadlines
git commit -m 'Persist actual-time premarket evidence [skip ci]'
for attempt in 1 2 3; do
  git fetch origin main
  git rebase origin/main
  check_deadlines
  if git push origin HEAD:main; then emit true; exit 0; fi
  sleep $((attempt * 2))
done
echo 'Failed to persist premarket evidence without rewriting history' >&2
exit 1
