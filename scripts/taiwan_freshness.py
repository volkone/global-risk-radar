"""Exchange-session freshness and a persisted, shared post-close request budget."""
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

TAIPEI = ZoneInfo("Asia/Taipei")
CUTOFFS = {"cash_inst": time(17), "futures": time(20),
           "margin": time(21), "maint": time(21)}
POSTCLOSE = time(21, 30)
MAX_ATTEMPTS = 2

def expected_session(now, calendar, cutoff):
    local = now.astimezone(TAIPEI)
    day = local.date() - timedelta(days=local.time() < cutoff)
    while day in calendar:
        if calendar[day]:
            return day.isoformat()
        day -= timedelta(days=1)
    return None

def expected_dates(now, calendar):
    return {key: expected_session(now, calendar, cutoff) for key, cutoff in CUTOFFS.items()}

def records(metrics):
    return {
        "margin": metrics.get("margin", {}).get("official_sources", {}).get("margin", {}),
        "cash_inst": metrics.get("inst", {}).get("official_sources", {}).get("cash_inst", {}),
        "futures": metrics.get("inst", {}).get("official_sources", {}).get("futures", {}),
        "maint": metrics.get("maint", {}),
    }

def current(record, expected, now, calendar):
    if not expected or record.get("status") != "ok" or record.get("cache_status") == "stale" or record.get("last_error"):
        return False
    try:
        observed = date.fromisoformat(record["date"])
        return expected <= observed.isoformat() <= now.astimezone(TAIPEI).date().isoformat() and bool(calendar.get(observed))
    except (KeyError, TypeError, ValueError):
        return False

def plan(metrics, prior, now, calendar):
    expected = expected_dates(now, calendar)
    anchor = expected_session(now, calendar, POSTCLOSE)
    attempts = list(prior.get("attempts", [])) if prior.get("session") == anchor else []
    observations = records(metrics)
    missing = [k for k, day in expected.items() if day and not current(observations[k], day, now, calendar)]
    # Earlier official releases can still be collected by the normal hourly
    # workflow. After 21:00 defer today's remaining requests to the fixed batch.
    local = now.astimezone(TAIPEI)
    if time(21) <= local.time() < POSTCLOSE and calendar.get(local.date()):
        missing = [k for k in missing if expected[k] != local.date().isoformat()]
    nightly = [k for k in missing if anchor and expected[k] <= anchor]
    allowed = [k for k in missing if k not in nightly]
    retry_window = not attempts or local.date().isoformat() != anchor or local.time() >= time(21, 50)
    if nightly and len(attempts) < MAX_ATTEMPTS and retry_window:
        allowed.extend(nightly)
        attempts.append({"started_at": now.isoformat(), "sources": nightly})
    return expected, allowed, {"session": anchor, "attempts": attempts, "max_attempts": MAX_ATTEMPTS}

def report(metrics, ledger, now, calendar):
    expected = expected_dates(now, calendar)
    rows = {}
    for k, record in records(metrics).items():
        ok = current(record, expected[k], now, calendar)
        rows[k] = {"expected_date": expected[k], "observed_date": record.get("date"),
                   "status": "complete" if ok else "overdue" if expected[k] else "calendar_unverified"}
    complete = all(row["status"] == "complete" for row in rows.values())
    return dict(ledger, checked_at=now.isoformat(), complete=complete, sources=rows,
                retry_remaining=max(0, MAX_ATTEMPTS-len(ledger["attempts"])))
