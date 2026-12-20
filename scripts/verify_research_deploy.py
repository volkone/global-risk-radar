"""Cross-check the publication bundle before uploading it to GitHub Pages."""
import hashlib
import json
import math
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PANEL = "storage/phase4_publication_aware_panel.json"


def read(name):
    return json.loads((ROOT / "docs" / f"{name}.json").read_text(encoding="utf-8"))


def require(condition, message):
    if not condition:
        raise SystemExit(f"Research bundle validation failed: {message}")


def verify_series(rows, name):
    dates = [datetime.fromisoformat(row["date"].replace("Z", "+00:00")) for row in rows]
    require(all(a < b for a, b in zip(dates, dates[1:])), f"{name}: dates must increase")
    for row in rows:
        score = row["score"]
        require(score is None or (type(score) in (int, float) and math.isfinite(score) and 0 <= score <= 100),
                f"{name}: invalid score for {row['date']}")
        require(isinstance(row["components"], list), f"{name}: missing factors for {row['date']}")
    return sum(row["score"] is not None for row in rows)


def main():
    snapshot, quality = read("data"), read("quality")
    dashboard, scores = read("risk_dashboard"), read("scores")
    calibration, replay = read("calibration"), read("pit_full_replay_audit")
    global_archive, readiness = read("global_history"), read("model_readiness")
    health = read("forward_health")
    digest = hashlib.sha256((ROOT / PANEL).read_bytes()).hexdigest()
    require(snapshot["metrics"] and snapshot["updated_utc"] == quality["snapshot_updated_at"],
            "market quality must refer to the published snapshot")
    watch = snapshot["taiwan_crash_watch"]
    credit = watch.get("credit") or {}
    if credit.get("date"):
        source = read("taiwan_credit_history")["records"][credit["date"]]
        maintenance = snapshot["metrics"]["maint"]
        require(maintenance["date"] == credit["date"] and maintenance["value"] == credit["maintenance_pct"],
                "official maintenance metric and credit panel disagree")
        require(all(credit[key] == value for key, value in source.items()),
                "credit panel and official archive disagree")
    breadth = watch.get("trend_breadth") or {}
    history = read("taiwan_market_breadth")["records"]
    for market, item in breadth.get("markets", {}).items():
        source = history[item["date"]][market]
        for window in ("ma20", "ma60"):
            if window not in item:
                continue
            measure = item[window]
            require(measure == source[window] and 0 <= measure["above"] <= measure["eligible"]
                    <= item["stocks_with_close"] and
                    measure["pct"] == round(100 * measure["above"] / measure["eligible"], 4),
                    f"{market} {window}: invalid breadth observation")
    require(dashboard["generated_at"] == scores["generated_at"] and
            all(dashboard[key] == scores[key] for key in ("global", "taiwan", "formal_model_status")),
            "dashboard and scores disagree")
    require(all(panel_hash == digest for panel_hash in (
        dashboard["source_panel_sha256"], calibration["source_panel_sha256"],
        replay["input_sha256"][PANEL], global_archive["input_sha256"][PANEL])),
        "panel SHA-256 mismatch")
    rows = dashboard["taiwan_history"]
    valid = verify_series(rows, "Taiwan reconstruction")
    require(len(rows) == dashboard["historical_sessions"] == calibration["historical_sessions"] == replay["sessions"],
            "Taiwan historical session count mismatch")
    require(valid == dashboard["valid_historical_scores"] == calibration["valid_historical_scores"],
            "Taiwan valid score count mismatch")
    require(replay["mismatch_count"] == 0, "PIT replay differences detected")
    archive_rows = global_archive["records"]
    require(len(archive_rows) == global_archive["sessions"] and
            verify_series(archive_rows, "Global reconstruction") == global_archive["valid_scores"],
            "global reconstruction count mismatch")
    from scores import GLOBAL_MODEL_ID, GROUPS
    from us_market_breadth import validate_metric as validate_us_breadth, timestamp, load_records
    from us_breadth_history import load_archive, HISTORY
    from global_history import at_or_before
    archive=load_archive(ROOT)
    require(archive is not None and global_archive["model_id"]==GLOBAL_MODEL_ID+"_descriptive",
            "historical market breadth archive/model missing")
    require(global_archive["input_sha256"][str(HISTORY)]==hashlib.sha256((ROOT/HISTORY).read_bytes()).hexdigest(),
            "historical breadth archive digest mismatch")
    if global_archive.get("pre_window_fred_warmup"):
        from global_score_warmup import ARCHIVE as WARMUP, validate as validate_warmup
        base_fred=json.loads((ROOT/"storage/historical_fred_factors.json").read_bytes())["series"]
        raw_warmup=(ROOT/WARMUP).read_bytes()
        warmup=validate_warmup(json.loads(raw_warmup),base_fred)
        require(global_archive["input_sha256"][str(WARMUP)]==hashlib.sha256(raw_warmup).hexdigest() and
                global_archive["pre_window_fred_warmup"]=={k:len(v["history"]) for k,v in warmup["series"].items()},
                "global pre-window warmup provenance mismatch")
    review=read("us_breadth_source_review")
    require(review["archive_rows_sha256"]==archive["rows_sha256"] and
            review["archive_response_sha256"]==archive["response_sha256"],
            "historical breadth source review mismatch")
    by={r["date"]:r["value"] for r in archive["rows"]}
    require(all(by.get(r["date"])==r["historical_pct"] for r in review["comparison_records"]),
            "historical source overlap evidence mismatch")
    index=json.loads((ROOT/"storage/historical_nasdaq100.json").read_bytes())["history"]
    n_breadth=0
    n_full=0
    def check_global(r):
        cs=r["components"]
        require({c["metric"]:c["weight"] for c in cs}==GROUPS["global"] and
                len(cs)==len(GROUPS["global"]),"global factor weights changed")
        used=sum(c["weight"] for c in cs if c["eligible"])
        require(r["coverage"]==round(used/100,4),"global coverage differs from eligible weights")
        b=next(c for c in cs if c["metric"]=="breadth")
        if b["eligible"]:
            require(b["signal"]==round(100-b["raw_value"],2) and b["measure"]=="sp500_above_sma50",
                    "market breadth formula/measure mismatch")
        else:
            require(b["signal"] is None,"blocked breadth became a zero-risk signal")
        return b
    for r in archive_rows:
        b=check_global(r)
        current=at_or_before(index,r["date"],7)
        expected=by.get(current["date"]) if current else None
        require(b["eligible"]==(expected is not None),"historical breadth missing/extra dated match")
        if b["eligible"]:
            require(b["raw_value"]==expected and b["observed_date"]==current["date"],
                    "historical breadth observed date/value mismatch")
            n_breadth+=1
        n_full+=int(r["coverage"]==1 and r["score"] is not None)
    require(n_breadth==global_archive["breadth_eligible_sessions"]==review["matched_panel_sessions"] and
            n_full==global_archive["full_coverage_scores"],"historical breadth coverage summary mismatch")
    g=dashboard["global"]
    require(g["model_id"]==GLOBAL_MODEL_ID,"new global model version mismatch")
    b=check_global(g)
    qualified=quality["metrics"].get("breadth",{}).get("quality")=="pass"
    require(b["eligible"]==qualified,"live breadth eligibility disagrees with quality")
    if qualified:
        current=validate_us_breadth(snapshot["metrics"]["breadth"],timestamp(snapshot["updated_utc"]))
        retained=load_records(ROOT,timestamp(snapshot["updated_utc"]))
        require(retained.get(current["date"])==current and b["raw_value"]==current["ma50"]["pct"],
                "live market breadth not tied to accepted retained observation")
    verify_series(dashboard["global_history"], "v3 actual global snapshots")
    require(all(r["model_id"]==GLOBAL_MODEL_ID for r in dashboard["global_history"]),
            "mixed global model versions")
    verify_series(dashboard["global_legacy_history"], "v2 archived global snapshots")
    require(all(r["model_id"]=="global_rate_v2" for r in dashboard["global_legacy_history"]),
            "legacy global snapshots overwritten or mixed")
    print("US_BREADTH_BUNDLE", "coverage",g["coverage"],"eligible",b["eligible"],
          "historical",n_breadth,"full",n_full)
    verify_series(dashboard["prospective_history"], "Legacy prospective predictions")
    warm_rows=dashboard["warmstart_prospective_history"]
    verify_series(warm_rows, "V2 prospective predictions")
    # Re-evaluate against the exact publication clock and original V2 files;
    # a deployment racing across a close cutoff must not change the result.
    from model_gate import evaluate_gate_with_audit
    from dashboard_scores import v2_score_row, official_v2_score
    parent_hash=hashlib.sha256((ROOT/"docs/phase4_frozen_prospective_protocol.json").read_bytes()).hexdigest()
    checked_gate, v2=evaluate_gate_with_audit(ROOT,digest,parent_hash,
        now=datetime.fromisoformat(readiness["evaluated_at_utc"]))
    require(checked_gate==readiness,"formal gate does not match independently read V2 evidence")
    require(warm_rows==[v2_score_row(record,v2.distributions) for record in v2.records],
            "published V2 rows do not match audited immutable forecasts")
    warm_status=read("warmstart_forward_status")
    require(warm_status["research_use_requires_forward_validation"] is False
            and warm_status["production_scoring_authorized"] is False
            and warm_status["independent_validation_passed"] is False
            and dashboard["taiwan"]["research_use_requires_forward_validation"] is False,
            "research and formal validation are not separated")
    if not v2.error:
        from warmstart_forward import report_horizons
        preds=[record["prediction"] for record in v2.records]
        require(warm_status["horizons"]==report_horizons(preds,v2.days),"V2 maturity audit mismatch")
        require(len(warm_rows)==warm_status["predictions"]==len(preds),"V2 count discrepancy")
        require(all(r["date"]==p["forecast_session"] and r["score"]==p["score"] and
                    r["created_at_utc"]==p["created_at_utc"] for r,p in zip(warm_rows,preds)),
                "V2 immutable prediction mismatch")
    else:
        require(not warm_rows and dashboard["taiwan"]["warmstart_error"] and not v2.check["passed"],
                "V2 audit failure not withheld")
    require(dashboard["taiwan"]["quality_gate"] == readiness and
            dashboard["formal_model_status"] == readiness["status"], "formal gate mismatch")
    formal=official_v2_score(readiness,warm_rows)
    taiwan=dashboard["taiwan"]
    auth=next(c for c in readiness["checks"] if c["id"]=="authorization")
    require(taiwan["formal_scoring_authorized"] is auth["passed"] is readiness["production_scoring_authorized"]
            and taiwan["formal_authorization_sha256"]==auth["authorization_sha256"]==readiness["authorization_sha256"]
            and taiwan["formal_scoring_scope"]==auth["authorization_scope"]==readiness["authorization_scope"]
            and taiwan["formal_validation_basis"]==auth["validation_basis"]==readiness["validation_basis"]
            and taiwan["independent_validation_passed"] is readiness["independent_validation_passed"] is False
            and taiwan["live_trading_authorized"] is readiness["live_trading_authorized"] is False,
            "scoped risk-display authorization is not separate from independent validation/trading")
    if auth["passed"]:
        from model_gate import AUTHORIZATION_SCOPE, AUTHORIZATION, AUTHORIZATION_LIMITS
        require(auth["authorization_scope"]==AUTHORIZATION_SCOPE
                and auth["authorization_sha256"]==hashlib.sha256((ROOT/AUTHORIZATION).read_bytes()).hexdigest()
                and all(auth[key] is False for key in AUTHORIZATION_LIMITS),
                "authorization manifest or limits are inconsistent")
    require(taiwan["formal_model_validated"] is bool(formal)
            and taiwan["score"]==(formal["score"] if formal else None)
            and taiwan["as_of"]==(formal["date"] if formal else None)
            and taiwan["formal_forecast_sha256"]==(formal["forecast_sha256"] if formal else None)
            and taiwan["formal_target_session"]==(formal["next_session"] if formal else None)
            and taiwan["components"]==(formal["components"] if formal else []),
            "formal Taiwan score is unauthorized or not the same verified V2 forecast")
    print("V2_GATE",v2.check["reason_code"],v2.check.get("forecast_session"),
          "target",v2.check.get("next_session"),"passed",v2.check["passed"],
          "formal",readiness["status"])
    print("SCOPED_AUTHORIZATION",auth["passed"],auth["authorization_scope"],
          "independent_validation",readiness["independent_validation_passed"],
          "live_trading",readiness["live_trading_authorized"],
          "formal_score",taiwan["score"])
    require(all(type(health[key]) is int and health[key] >= 0 for key in ("snapshots", "predictions", "outcomes")),
            "invalid forward collection counters")
    print(f"Research bundle PASS: Taiwan {valid}/{len(rows)}, global "
          f"{global_archive['valid_scores']}/{len(archive_rows)}, PIT {replay['checks']} checks, "
          f"formal gate {readiness['status']}")


if __name__ == "__main__":
    main()
