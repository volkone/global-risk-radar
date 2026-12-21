"""Reserve the night's bounded requests before collection; persist before network I/O."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

from taiwan_crash_watch import ROOT, calendar
from taiwan_freshness import plan

def main():
    snapshot = json.loads((ROOT / "docs/data.json").read_text())
    path = ROOT / "storage/postclose_attempts.json"
    prior = json.loads(path.read_text()) if path.exists() else snapshot.get("postclose_status", {})
    now = datetime.now(timezone.utc)
    expected, allowed, ledger = plan(snapshot.get("metrics", {}), prior, now, calendar())
    # No new attempt means no need to write a new reservation on every hourly run.
    if prior != ledger or not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n")
    Path(os.environ["RADAR_POSTCLOSE_PLAN"]).write_text(json.dumps(
        {"planned_at": now.isoformat(), "expected": expected, "allowed": allowed, "ledger": ledger}))
    print("Reserved daily requests:", allowed, "night ledger:", ledger)

if __name__ == "__main__":
    main()
