"""3B integration: versioned PIT panel + frozen research scores + daily prototypes.
Historical ranks use the frozen all-history reference distribution: descriptive
reconstruction only, NEVER a historical real-time forecast or new backtest.
"""
import copy
import datetime as dt
import hashlib
import json
import sqlite3
from zoneinfo import ZoneInfo
from phase5_forward_capture import verify_frozen
from phase5_forward_ledger import KEYS, frozen_distributions, verified_snapshot, score as frozen_score
from backtest_phase2_research import prepare, percentile, numeric
from history import ROOT, DATABASE
from scores import GLOBAL_MODEL_ID

PANEL = ROOT / 'storage/phase4_publication_aware_panel.json'
OUT = ROOT / 'docs/risk_dashboard.json'
LABELS = ['外資台指期淨空壓力', '融資 20 日減槓桿', '法人現貨 5 日淨賣超',
          '台幣 20 日貶值', '高收益債利差 20 日擴大', 'VIX 水準']


def clean_rows(rows):
    dates = [r['date'] for r in rows]
    if dates != sorted(set(dates)):
        raise ValueError('duplicate_or_unsorted_sessions')
    result = copy.deepcopy(rows)
    for r in result:
        tx = [r.get(k) for k in ('tx_oi_long_contracts','tx_oi_short_contracts','tx_oi_net_contracts')]
        if not all(numeric(v) for v in tx) or min(tx[:2]) < 0 or tx[0]-tx[1] != tx[2]:
            r['tx_oi_net_contracts'] = None
        if not numeric(r.get('margin_balance_twd')) or r['margin_balance_twd'] <= 0:
            r['margin_balance_twd'] = None
        if not numeric(r.get('cash_institutional_net_twd')):
            r['cash_institutional_net_twd'] = None
        for k, o in r['us_previous_dated_observations'].items():
            valid = (numeric(o.get('value')) and o.get('time_gate_passed') is True
                     and o.get('stale') is False and isinstance(o.get('observed_date'),str)
                     and o['observed_date'] < r['date'])
            if o.get('conservative_earliest_use_at_taipei'):
                valid = valid and (dt.datetime.fromisoformat(o['conservative_earliest_use_at_taipei'])
                                   <= dt.datetime.fromisoformat(o['decision_at_taipei']))
            if not valid:
                o['value'] = None
    return result


def components(feat, distributions):
    result = []
    for key, label in zip(KEYS, LABELS):
        val = (feat or {}).get(key)
        rank = percentile(val, distributions[key]) if numeric(val) and distributions[key] else None
        result.append({'metric':key,'label':label,'raw_value':val,'signal':rank,
                       'eligible':rank is not None,'reason':None if rank is not None else '缺值、品質未過或尚未滿足回看期'})
    used = sum(c['eligible'] for c in result)
    for c in result:
        c['effective_weight'] = 1/used if c['eligible'] and used else 0
        c['contribution'] = c['signal']/used if c['eligible'] and used else None
    return result


def reconstruct(rows, distributions, lag):
    feats = prepare(clean_rows(rows))
    history = []
    for i, r in enumerate(rows):
        source = i-lag
        cs = components(feats[source] if source >= 0 else None, distributions)
        n = sum(c['eligible'] for c in cs)
        score = round(sum(c['contribution'] or 0 for c in cs),5) if n >= 5 else None
        history.append({'date':r['date'],'score':score,'coverage':n/6,
                        'signal_date':rows[source]['date'] if source >= 0 else None,
                        'components':cs,'status':'historical_reconstruction' if score is not None else 'insufficient_coverage'})
    return history


def calibration_report(panel, digest, frozen, history):
    features = prepare(clean_rows(panel['rows']))
    distributions = frozen_distributions()
    latest = next((r for r in reversed(history) if r['score'] is not None), None)
    signals = {}
    for key, label in zip(KEYS, LABELS):
        c = next((c for c in (latest or {}).get('components',[]) if c['metric']==key), {})
        signals[key] = dict(c, label=label,
            raw_observations=len(panel['rows']),
            transformed_observations=sum(numeric((f or {}).get(key)) for f in features),
            reference_observations=len(distributions[key]),
            current_date=(latest or {}).get('signal_date'),
            status='research_calibrated' if c.get('eligible') else 'insufficient_history')
    return {'schema_version':2,'model_id':'frozen_six_factor_research',
            'model_status':'research_only','source_panel_sha256':digest,
            'historical_sessions':len(panel['rows']),
            'valid_historical_scores':sum(r['score'] is not None for r in history),
            'method':'frozen_reference_distribution_descriptive_reconstruction',
            'signals':signals,'latest_research':latest,
            'research_threshold':frozen['alert_score_threshold_frozen_before_future_outcomes'],
            'notes':['使用與儀表板相同六因子、PIT 資料及凍結參考分布。',
                     '歷史重建不是當時已發出的訊號，也不是新的獨立回測。',
                     '舊五項加權原型已停用；不將三年資料直接拼接到不同定義的舊訊號。']}


def v2_score_row(record, distributions):
    pred = record['prediction']
    return {
        'date':pred['forecast_session'],'score':pred['score'],
        'signal_date':pred['signal_observed_session'],
        'components':components(pred['model_feature_values'], distributions),
        'status':'prospective_research_warmstart','created_at_utc':pred['created_at_utc'],
        'next_session':pred['next_session'],'warmup_sessions':pred['warmup_sessions'],
        'forecast_version':pred['version'],'protocol_sha256':pred['protocol_sha256'],
        'forecast_sha256':record['forecast_sha256'],'inputs_sha256':pred['inputs_sha256'],
        'capture_deadline_taipei':pred['capture_deadline_taipei'],
        'github_run_id':pred['github_run_id'],'valid_factors':pred['valid_factors'],
    }


def official_v2_score(gate, rows):
    """Formal display can use only the exact V2 forecast proven by this gate."""
    if gate['status'] != 'PASS':
        return None
    checks = {c['id']:c for c in gate['checks']}
    proof = checks.get('current_forecast', {})
    auth = checks.get('authorization', {})
    from model_gate import AUTHORIZATION_SCOPE, AUTHORIZATION_LIMITS
    if (set(checks) != {'publication','calendar','validation','authorization','current_forecast'}
            or not all(c['passed'] is True for c in checks.values())
            or proof.get('forecast_version') != 'warmstart_v2'
            or gate.get('production_scoring_authorized') is not True
            or auth.get('authorization_scope') != AUTHORIZATION_SCOPE
            or not auth.get('authorization_sha256')
            or gate.get('authorization_sha256') != auth['authorization_sha256']
            or gate.get('authorization_scope') != AUTHORIZATION_SCOPE
            or gate.get('validation_basis') != 'historical_expanding_window'
            or any(auth.get(k) is not False for k in AUTHORIZATION_LIMITS)
            or gate.get('independent_validation_passed') is not False
            or gate.get('live_trading_authorized') is not False):
        raise ValueError('formal_gate_inconsistent')
    row = next((r for r in rows if r.get('forecast_sha256') == proof['forecast_sha256']),None)
    if (not row or row['status'] != 'prospective_research_warmstart'
            or row['date'] != proof['forecast_session'] or row['next_session'] != proof['next_session']
            or row['created_at_utc'] != proof['created_at_utc'] or row['score'] != proof['score']
            or row['inputs_sha256'] != proof['inputs_sha256']
            or row['protocol_sha256'] != proof['protocol_sha256']
            or row['forecast_version'] != proof['forecast_version']):
        raise ValueError('formal_forecast_not_same_audited_v2_record')
    return row


def integrate(report, data):
    frozen = verify_frozen()
    raw = PANEL.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    timing = json.loads((ROOT/'docs/phase4_publication_timing_audit.json').read_text())
    if timing['output_sha256'] != digest:
        raise ValueError('publication_panel_audit_hash_mismatch')
    panel = json.loads(raw)
    history = reconstruct(panel['rows'], frozen_distributions(), frozen['post_close_feature_action_lag_taiwan_sessions'])
    latest = next((r for r in reversed(history) if r['score'] is not None), None)
    # Only expose already-issued and traceable prospective predictions. Never issue here.
    forecasts = []
    protocol_hash = hashlib.sha256((ROOT/'docs/phase4_frozen_prospective_protocol.json').read_bytes()).hexdigest()
    for path in sorted((ROOT/'storage/prospective/forecasts').glob('*.json')):
        pred = json.loads(path.read_text())
        if pred['frozen_protocol_sha256'] != protocol_hash:
            raise ValueError('forecast_protocol_mismatch')
        for date, expected_hash in pred['feature_source_snapshots_sha256'].items():
            _, actual_hash = verified_snapshot(ROOT/'storage/prospective/snapshots'/f'{date}.json')
            if actual_hash != expected_hash:
                raise ValueError('forecast_snapshot_hash_mismatch')
        created = dt.datetime.fromisoformat(pred['created_at_utc'])
        if (created.astimezone(ZoneInfo('Asia/Taipei')).date().isoformat() != pred['forecast_session']
                or path.stem != pred['forecast_session']
                or len(pred['feature_source_snapshots_sha256']) < 23
                or frozen_score(pred['model_feature_values'], frozen_distributions()) != pred['score']):
            raise ValueError('forecast_time_or_model_score_mismatch')
        forecasts.append({'date':pred['forecast_session'],'score':pred['score'],
                          'signal_date':pred['signal_observed_session'],
                          'components':components(pred['model_feature_values'], frozen_distributions()),
                          'status':'prospective_research','created_at_utc':pred['created_at_utc']})
    # V2 uses verified dated inputs for warm-up, but its forward-only cohort
    # must remain separate from the original immutable first-seen records.
    # A missing/failed collection never blocks the historical research panel.
    from model_gate import evaluate_gate_with_audit
    gate, v2 = evaluate_gate_with_audit(ROOT, digest, protocol_hash)
    warmstart_forecasts = [v2_score_row(record,v2.distributions) for record in v2.records]
    warmstart_candidate = warmstart_forecasts[-1] if warmstart_forecasts else None
    warmstart_error = v2.error
    try:
        import warmstart_forward as warm
        if not v2.error and v2.status.get('research_reconstruction'):
            reconstructed=warm.audit_research(v2.status['research_reconstruction'],v2.days,
                gate['warmstart_protocol_sha256'],v2.distributions)
            if not warmstart_candidate or reconstructed['date']>warmstart_candidate['date']:
                warmstart_candidate={'date':reconstructed['date'],'score':reconstructed['score'],
                    'signal_date':reconstructed['signal_observed_session'],
                    'components':components(reconstructed['model_feature_values'],v2.distributions),
                    'status':'historical_warmstart_research','computed_at_utc':reconstructed['computed_at_utc'],
                    'warmup_sessions':warm.WINDOW}
    except (OSError,KeyError,TypeError,ValueError,RuntimeError) as exc:
        # A failed optional reconstruction cannot promote or erase an
        # independently audited, actually issued V2 forecast.
        warmstart_error = str(exc)[:160]
    official = official_v2_score(gate, warmstart_forecasts)
    (ROOT/'docs/model_readiness.json').write_text(json.dumps(gate,ensure_ascii=False,indent=2)+'\n')
    calibration = calibration_report(panel, digest, frozen, history)
    (ROOT/'docs/calibration.json').write_text(json.dumps(calibration,ensure_ascii=False,indent=2)+'\n')
    report['taiwan_legacy_prototype'] = dict(report['taiwan'], deprecated=True, use_scope='inactive_legacy_diagnostic')
    research_candidates = [r for r in (latest, forecasts[-1] if forecasts else None, warmstart_candidate) if r]
    current_research = max(research_candidates,key=lambda r:r['date']) if research_candidates else None
    report['taiwan'] = {
        'status':'authorized_scoped_historical' if official else 'formal_model_blocked','score':official['score'] if official else None,'coverage':sum(c['eligible'] for c in official['components'])/6 if official else 0,
        'components':official['components'] if official else [], 'formal_model_validated':bool(official),
        'as_of':official['date'] if official else None,'quality_gate':gate,
        'formal_forecast_sha256':official['forecast_sha256'] if official else None,
        'formal_target_session':official['next_session'] if official else None,
        'formal_scoring_authorized':gate['production_scoring_authorized'],
        'formal_authorization_sha256':gate['authorization_sha256'],
        'formal_scoring_scope':gate['authorization_scope'],
        'formal_validation_basis':gate['validation_basis'],
        'independent_validation_passed':False,'live_trading_authorized':False,
        'reason':'；'.join(gate['blockers']),
        'latest_research':current_research,
        'warmstart_error':warmstart_error,'research_use_requires_forward_validation':False,
        'research_threshold':frozen['alert_score_threshold_frozen_before_future_outcomes'],
        'research_min_factors':5,'research_factor_count':6}
    report['schema_version'] = 3
    report['model_status'] = 'separate_global_prototype_and_evidence_gated_taiwan'
    report['disclaimer'] = ('Global is provisional; historical Taiwan reconstruction is research-only. '
                            'Formal Taiwan risk-score display is limited to the explicitly authorized historical-validation scope and a fresh V2 forecast. '
                            'This is not independent prospective validation, probability, or trading authorization.')
    report['global']['model_id'] = GLOBAL_MODEL_ID
    report['global']['as_of'] = data.get('updated_utc')
    used = sum(c['weight'] for c in report['global']['components'] if c['eligible'])
    for c in report['global']['components']:
        c['contribution'] = c['signal']*c['weight']/used if c['eligible'] and used else None
    report['formal_model_status'] = gate['status']
    stamp = data.get('updated_utc') or report['generated_at']
    with sqlite3.connect(DATABASE) as db:
        db.execute('CREATE TABLE IF NOT EXISTS pit_panel_versions (sha256 TEXT, session_date TEXT, row_json TEXT NOT NULL, PRIMARY KEY(sha256,session_date))')
        db.executemany('INSERT OR IGNORE INTO pit_panel_versions VALUES(?,?,?)',
                       [(digest,r['date'],json.dumps(r,ensure_ascii=False,allow_nan=False)) for r in panel['rows']])
        db.execute('CREATE TABLE IF NOT EXISTS dashboard_score_snapshots (observed_at TEXT, model TEXT, payload TEXT NOT NULL, PRIMARY KEY(observed_at,model))')
        db.execute('INSERT OR IGNORE INTO dashboard_score_snapshots VALUES(?,?,?)',
                   (stamp,GLOBAL_MODEL_ID,json.dumps(report['global'],ensure_ascii=False,allow_nan=False)))
        global_history = [dict(date=s, **json.loads(payload)) for s,payload in db.execute(
            "SELECT observed_at,payload FROM dashboard_score_snapshots WHERE model=? ORDER BY observed_at",(GLOBAL_MODEL_ID,))]
        global_legacy_history = [dict(date=s, **json.loads(payload)) for s,payload in db.execute(
            "SELECT observed_at,payload FROM dashboard_score_snapshots WHERE model='global_rate_v2' ORDER BY observed_at")]
    payload = {'schema_version':1,'generated_at':report['generated_at'],
               'formal_model_status':gate['status'],'source_panel_sha256':digest,
               'historical_sessions':len(history), 'valid_historical_scores':sum(r['score'] is not None for r in history),
               'global':report['global'],'taiwan':report['taiwan'],
               'taiwan_history':history,'global_history':global_history,'global_legacy_history':global_legacy_history,'prospective_history':forecasts,
               'warmstart_prospective_history':warmstart_forecasts,
               'limitations':['台灣歷史曲線使用全期間凍結分布重建，並非當時發出的預測，不能作為無前視回測績效。',
                              '全球 v3 以 S&P 500 站上 50 日線比例補入原有 10% 權重；全球 v2 留存獨立封存。兩種版本不混接。',
                              '全球逐次留存與三年描述性重建分開顯示；重建曲線不是事前預測或 PIT 回測。',
                              '研究分數不是下跌機率；全球原型與台灣六因子模型不宜直接比較高低。',
                              '歷史補暖與事前留存的新版前瞻預測分開；研究使用不須等待前瞻樣本成熟。',
                              '正式評分依限定的歷史驗證授權與有效 V2 原始預測關卡判定；不代表已通過獨立前瞻可靠性驗證，不授權交易。資料不齊不等於低風險。']}
    OUT.write_text(json.dumps(payload,ensure_ascii=False,separators=(',',':'),allow_nan=False)+'\n')
    print('3B dashboard:',len(history),'sessions;',payload['valid_historical_scores'],'research scores; formal',gate['status'])
    return report
