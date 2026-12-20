"""Read-only V2 eligibility evidence. Never issue forecasts or authorize a model.

Issuance closes at 08:30 before the next official Taiwan session. A timely
immutable forecast is current until that session's 14:15 close-report cutoff;
afterward only a newly issued forecast for the new anchor can qualify.
"""
import datetime as dt
import hashlib
import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import warmstart_forward as warm
from taiwan_crash_watch import load_calendar

PANEL = 'storage/phase4_publication_aware_panel.json'
PARENT = 'docs/phase4_frozen_prospective_protocol.json'
STATUS = 'docs/warmstart_forward_status.json'
PRED = 'storage/prospective/v2/forecasts'
EVIDENCE = 'storage/prospective/v2/evidence'
CALENDAR = (
    'storage/official_calendar/trading_days.csv',
    'storage/official_calendar/crash_watch_2026.json',
    'storage/official_calendar/crash_watch_2027.json',
)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def read_record(path):
    raw = path.read_bytes()
    obj = json.loads(raw)
    if not isinstance(obj, dict):
        raise ValueError('not_a_JSON_object:' + path.name)
    return obj, digest(raw)


def forecast_window(now, days):
    """Publication freshness, not permission to issue or backdate a forecast."""
    local_day = now.astimezone(warm.TZ).date()
    if local_day not in days:
        raise ValueError('official_calendar_not_available_for_evaluation_date')
    through = dt.date.fromisoformat(warm.completed_through(now))
    anchors = warm.sessions_through(through, 1, days)
    if not anchors:
        raise ValueError('latest_completed_official_session_not_available')
    anchor = anchors[0]
    following = warm.next_sessions(anchor, 1, days)
    if not following:
        raise ValueError('next_official_session_not_available')
    next_day = following[0]
    return anchor, next_day, warm.moment(next_day, warm.BEFORE_OPEN), warm.moment(next_day, warm.CLOSE_REPORT)


def retained_inputs(root, pred):
    """Match retained dated response evidence, not mutable history or live APIs.

    The original HTTP response hashes are carried in those records; raw HTTP
    bodies are not generally archived. Do not claim minute-level publication
    certification or re-download sources as part of this gate.
    """
    matched = {}
    history_count = 0
    for day, fields in pred['inputs'].items():
        for key, evidence in fields.items():
            if evidence['provenance'] == 'official_dated_response':
                path = f'{EVIDENCE}/{key}/{day}.json'
                retained, raw_hash = read_record(root / path)
                if warm.canonical(evidence) != warm.canonical(retained):
                    raise ValueError('retained_response_evidence_mismatch:' + key + ':' + day)
                matched[path] = raw_hash
            else:
                # The immutable forecast inputs digest binds these validated
                # historical observations, including their known-at time.
                history_count += 1
    return {
        'official_response_evidence_count': len(matched),
        'validated_history_input_count': history_count,
        'retained_evidence_sha256': digest(warm.canonical(matched)),
    }


@dataclass
class V2Audit:
    check: dict
    records: list = field(default_factory=list)
    status: dict = field(default_factory=dict)
    days: dict = field(default_factory=dict)
    distributions: dict = field(default_factory=dict)
    error: str | None = None


def audit_v2(root, panel_hash, parent_hash, now):
    """Recompute actual V2 ledger from disk; no caller-provided display score."""
    root = Path(root).resolve()
    check = {
        'id': 'current_forecast', 'label': 'V2 可追溯前瞻分數',
        'passed': False, 'evidence': PRED + '/',
        'forecast_version': warm.VERSION, 'protocol_sha256': None,
        'reason_code': 'v2_audit_failed',
    }
    audit = V2Audit(check)
    try:
        spec, v2_hash = warm.protocol(root)
        if (digest((root / PANEL).read_bytes()) != panel_hash
                or spec['parent_protocol_sha256'] != parent_hash):
            raise ValueError('frozen_panel_or_parent_protocol_mismatch')
        check['protocol_sha256'] = v2_hash
        # Re-read the saved official calendar for each independent gate
        # evaluation. Never infer a missing session from a weekday alone.
        days = load_calendar(root)
        audit.days = days
        anchor, target, deadline, expiry = forecast_window(now, days)
        check.update(
            forecast_session=anchor, next_session=target,
            evidence=f'{PRED}/{anchor}.json',
            capture_deadline_taipei=deadline.isoformat(),
            valid_until_taipei=expiry.isoformat(),
            calendar_sha256=digest(warm.canonical({
                name: digest((root / name).read_bytes()) for name in CALENDAR
            })),
        )
        status, _ = read_record(root / STATUS)
        audit.status = status
        checked = warm.timestamp(status['checked_at_utc'])
        if (status.get('schema_version') != 2 or status.get('version') != warm.VERSION
                or status.get('protocol_sha256') != v2_hash
                or status.get('status') not in ('captured', 'waiting_for_valid_inputs', 'outside_capture_window')
                or checked > now):
            raise ValueError('warmstart_status_not_auditable')
        distributions = warm.frozen_distributions(root)
        audit.distributions = distributions
        records = []
        for path in sorted((root / PRED).glob('*.json')):
            pred, raw_hash = read_record(path)
            # The existing collector audit verifies issuance window, hashes,
            # 23-session warm-up, all source clocks, lag and frozen model score.
            warm.audit_forecast(pred, days, spec, v2_hash, distributions)
            created = warm.timestamp(pred['created_at_utc'])
            run_id = pred.get('github_run_id')
            if (pred['forecast_session'] != path.stem or created > now
                    or not isinstance(run_id, str) or not run_id.isascii() or not run_id.isdecimal()
                    or int(run_id) <= 0
                    or type(pred['score']) not in (int, float)
                    or not math.isfinite(pred['score']) or not 0 <= pred['score'] <= 100
                    or type(pred['valid_factors']) is not int):
                raise ValueError('forecast_file_time_run_or_score_mismatch:' + path.stem)
            evidence = retained_inputs(root, pred)
            records.append(dict(prediction=pred, forecast_sha256=raw_hash, **evidence))
        last = records[-1]['prediction'] if records else {}
        if (type(status.get('predictions')) is not int or status['predictions'] != len(records)
                or status.get('latest_prediction_session') != last.get('forecast_session')
                or status.get('latest_prediction_created_at_utc') != last.get('created_at_utc')
                or (last and checked < warm.timestamp(last['created_at_utc']))):
            raise ValueError('warmstart_status_ledger_mismatch')
        audit.records = records
        match = next((record for record in records
                      if record['prediction']['forecast_session'] == anchor), None)
        if match is None:
            if now >= deadline:
                check.update(reason_code='missed_issuance_deadline',
                             detail='未於次交易日 08:30 前留存合格 V2 預測；不補發。')
            elif now < warm.moment(anchor, warm.AFTER_CLOSE):
                check.update(reason_code='awaiting_issuance_window',
                             detail='上一筆預測已到期，等待資料日 20:00 後的新預測。')
            else:
                check.update(reason_code='missing_current_v2_forecast',
                             detail='尚無本交易日範圍的合格 V2 原始預測紀錄。')
            return audit
        pred = match['prediction']
        if pred['next_session'] != target or not (warm.timestamp(pred['created_at_utc']) <= now < expiry):
            check.update(reason_code='expired_or_wrong_target',
                         detail='V2 預測已到期或不對應下一官方交易日。')
            return audit
        check.update(
            passed=True, reason_code='verified_v2_forecast',
            detail='事前留存、官方交易日、輸入與來源證據雜湊及凍結分數重算一致；此項不等於正式模型授權。',
            created_at_utc=pred['created_at_utc'], started_at_utc=pred['started_at_utc'],
            signal_observed_session=pred['signal_observed_session'],
            github_run_id=pred['github_run_id'],
            forecast_sha256=match['forecast_sha256'], inputs_sha256=pred['inputs_sha256'],
            retained_evidence_sha256=match['retained_evidence_sha256'],
            official_response_evidence_count=match['official_response_evidence_count'],
            validated_history_input_count=match['validated_history_input_count'],
            score=pred['score'], valid_factors=pred['valid_factors'],
            source_release_minute_certified=pred['source_release_minute_certified'],
            independent_validation_passed=pred['independent_validation_passed'],
        )
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, AssertionError,
            AttributeError, IndexError, OverflowError) as exc:
        audit.records = []
        audit.error = warm.safe_error(exc)
        check.update(passed=False, reason_code='v2_audit_failed',
                     detail='V2 原始紀錄或來源證據未通過稽核：' + audit.error)
    return audit
