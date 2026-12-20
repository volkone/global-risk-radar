"""Version-2 forward research. Verified history warms the unchanged model;
only real pre-open issuance can enter this new, separate forward cohort.

Run from both the targeted capture job and the hourly radar job. Network
requests are bounded, missing historical inputs are recovered by exact date,
and successful evidence and forecasts are append-only. Official closing
prices can settle future outcomes even if an intervening collector run failed.
"""
import datetime as dt
import json
import os
import sqlite3
import tempfile
from pathlib import Path
from urllib.parse import urlencode

from audit_phase4_publication_timing import source_eligibility
from backfill_twse import parse_cash, parse_margin
from backtest_phase2_research import LOOKBACK, MIN_FEATURES, HORIZONS, numeric, prepare
from collect_taifex_three_year import extract as extract_tx
from evaluate_forward import metrics, nonoverlap
from history import DATABASE
from phase5_forward_capture import (ROOT, TZ, PROTOCOL, FRED, Fetcher,
                                    canonical, sha, utcnow, verify_frozen)
from phase5_forward_ledger import KEYS, frozen_distributions, score
from taiwan_crash_watch import calendar, sessions_through, fmtqik_month, FMTQIK

VERSION = 'warmstart_v2'
SPEC = ROOT / 'docs/phase5_warmstart_protocol.json'
STATUS = ROOT / 'docs/warmstart_forward_status.json'
STORE = ROOT / 'storage/prospective/v2'
EV = STORE / 'evidence'
PRED = STORE / 'forecasts'
OUT = STORE / 'outcomes'
DAILY = STORE / 'daily'
DAY = dt.timedelta(days=1)
WINDOW = LOOKBACK + 2 + 1
AFTER_CLOSE = dt.time(20)
BEFORE_OPEN = dt.time(8, 30)
CLOSE_REPORT = dt.time(14, 15)
PRICE_URL = FMTQIK
MARGIN_URL = 'https://www.twse.com.tw/rwd/zh/marginTrading/MI_MARGN'
CASH_URL = 'https://www.twse.com.tw/rwd/zh/fund/BFI82U'
TX_URL = 'https://www.taifex.com.tw/cht/3/futContractsDateExcel'
FRED_API = 'https://api.stlouisfed.org/fred/series/observations'
FIELDS = {
    'price': ('taiex.tw_price', 'TWSE', 'points', '', PRICE_URL),
    'margin': ('margin.margin', 'TWSE', 'TWD', 'TWSE上市市場', MARGIN_URL),
    'cash': ('inst.cash_inst', 'TWSE', 'TWD', '', CASH_URL),
}
TARGETS = tuple(sorted(HORIZONS))


def read(path):
    return json.loads(path.read_bytes())


def atomic(path, obj, once=False):
    """No partially written JSON; link is exclusive for immutable records."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(canonical(obj))
    try:
        if once:
            try:
                os.link(tmp, path)
                return True
            except FileExistsError:
                return False
        os.replace(tmp, path)
        return True
    finally:
        tmp.unlink(missing_ok=True)


def moment(day, localtime):
    return dt.datetime.combine(dt.date.fromisoformat(day), localtime, TZ)


def timestamp(value):
    t = dt.datetime.fromisoformat(value)
    if t.utcoffset() != dt.timedelta(0):
        raise ValueError('timestamp_not_UTC')
    return t


def safe_error(exc):
    # Source errors must not disclose the FRED API secret or request URL.
    message = str(exc)
    key = os.getenv('FRED_API_KEY', '').strip()
    if key:
        message = message.replace(key, '[redacted]')
    if 'api_key=' in message:
        message = message.split('api_key=')[0] + '[redacted]'
    return type(exc).__name__ + ': ' + message[:180]


def source_url(base, **params):
    return base + '?' + urlencode(params)


def protocol(root=None):
    folder=ROOT if root is None else Path(root)
    spec_path=SPEC if root is None else folder/'docs/phase5_warmstart_protocol.json'
    parent_path=PROTOCOL if root is None else folder/'docs/phase4_frozen_prospective_protocol.json'
    orig = verify_frozen(root)
    spec_raw = spec_path.read_bytes()
    spec = json.loads(spec_raw)
    if (spec['version'] != VERSION or spec['parent_protocol_sha256'] != sha(parent_path.read_bytes())
            or spec['lookback_sessions'] != LOOKBACK or spec['lag_sessions'] != 2
            or spec['minimum_factors'] != MIN_FEATURES
            or spec['threshold'] != orig['alert_score_threshold_frozen_before_future_outcomes']
            or spec['horizons'] != {str(k): v for k,v in HORIZONS.items()}
            or spec['minimum_nonoverlapping_matured_per_horizon'] != 30
            or spec['research_use_requires_forward_validation'] is not False
            or spec['production_scoring_authorized'] is not False
            or spec['freeze_at_utc'] != timestamp(spec['freeze_at_utc']).isoformat()):
        raise ValueError('warmstart_protocol_mismatch')
    return spec, sha(spec_raw)


def next_sessions(anchor, n, days):
    d = dt.date.fromisoformat(anchor) + DAY
    result = []
    while d in days and len(result) < n:
        if days[d]:
            result.append(d.isoformat())
        d += DAY
    return result


def window(now, days):
    local = now.astimezone(TZ)
    through = local.date() if local.time() >= AFTER_CLOSE else local.date() - DAY
    recent = sessions_through(through, 1, days)
    if not recent:
        raise ValueError('official_calendar_not_available')
    anchor = recent[-1]
    following = next_sessions(anchor, 1, days)
    if not following:
        raise ValueError('next_official_session_not_available')
    next_day = following[0]
    return anchor, next_day, moment(anchor, AFTER_CLOSE) <= now < moment(next_day, BEFORE_OPEN)


def completed_through(now):
    local = now.astimezone(TZ)
    day = local.date() if local.time() >= CLOSE_REPORT else local.date() - DAY
    return day.isoformat()


def valid_evidence(e, field, day, available_at):
    if (not isinstance(e, dict) or e.get('session_date') != day or e.get('field') != field
            or timestamp(e['known_at_utc']) > available_at):
        raise ValueError('evidence_identity_or_future_time:' + field + ':' + day)
    uri = e.get('source_url', '')
    value = e['value']
    kind = e.get('provenance')
    if kind not in ('validated_history', 'official_dated_response'):
        raise ValueError('unknown_input_provenance')
    if kind == 'official_dated_response':
        digest = e.get('response_sha256', '')
        if len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
            raise ValueError('invalid_response_hash')
    if timestamp(e['known_at_utc']) < moment(day, CLOSE_REPORT):
        raise ValueError('source_observed_before_market_close:' + field)
    if field in FIELDS:
        _, provider, unit, _, base = FIELDS[field]
        allowed_url = uri.startswith(base+'?') or (
            field=='price' and kind=='validated_history' and uri=='https://openapi.twse.com.tw/v1/exchangeReport/FMTQIK')
        if (e['provider'] != provider or e['unit'] != unit or not allowed_url
                or e['observed_date'] != day or not numeric(value)
                or (field == 'price' and not 1000 < value < 1000000)
                or (field == 'margin' and value <= 0)):
            raise ValueError('invalid_official_market_value:' + field)
    elif field == 'tx':
        if (e['provider'] != 'TAIFEX' or e['unit'] != 'contracts'
                or not uri.startswith(TX_URL+'?') or e['observed_date'] != day
                or not isinstance(value, dict)
                or not all(type(value.get(k)) is int for k in ('net','long','short'))
                or min(value['long'], value['short']) < 0
                or value['long'] + value['short'] <= 0
                or value['long'] - value['short'] != value['net']):
            raise ValueError('invalid_TXF_gross_or_net')
    elif field in ('fx', 'hy', 'vix'):
        observed = e['observed_date']
        cutoff = (dt.date.fromisoformat(day) - DAY).isoformat()
        if (e['provider'] != 'FRED/ALFRED' or e.get('series_id') != FRED[field]
                or e.get('asof_us_calendar_date') != cutoff or observed > cutoff
                or uri != 'https://fred.stlouisfed.org/series/' + FRED[field]
                or not numeric(value) or value < 0 or (field != 'hy' and value <= 0)
                or (dt.date.fromisoformat(day)-dt.date.fromisoformat(observed)).days > (21 if field == 'fx' else 7)):
            raise ValueError('invalid_or_stale_FRED_vintage:' + field)
        release, _ = source_eligibility(field, observed)
        if release is not None and release >= moment(day, dt.time(16)):
            raise ValueError('not_yet_eligible_FRED_value')
    else:
        raise ValueError('unknown_input_field')
    return e


def select_vintage(raw, field, day):
    """As of the prior US calendar day, same conservative H.10 clock as phase 4."""
    obj = json.loads(raw)
    cutoff = (dt.date.fromisoformat(day) - DAY).isoformat()
    if (obj.get('realtime_start') != cutoff or obj.get('realtime_end') != cutoff
            or not isinstance(obj.get('observations'), list)):
        raise ValueError('wrong_ALFRED_vintage_date')
    values = {}
    seen = set()
    for row in obj['observations']:
        d = dt.date.fromisoformat(row['date']).isoformat()
        if (d > cutoff or d in seen
                or row.get('realtime_start',cutoff) != cutoff
                or row.get('realtime_end',cutoff) != cutoff):
            raise ValueError('duplicate_or_future_FRED_observation')
        seen.add(d)
        if row['value'] in ('.', '', None):
            continue
        value = float(row['value'])
        if not numeric(value):
            raise ValueError('nonfinite_FRED_observation')
        earliest, _ = source_eligibility(field, d)
        if earliest is None or earliest < moment(day, dt.time(16)):
            values[d] = value
    if not values:
        raise ValueError('FRED_vintage_no_eligible_value')
    obs = max(values)
    return {'observed_date':obs, 'value':values[obs], 'asof_us_calendar_date':cutoff,
            'series_id':FRED[field], 'source_clock_certified':False}


class Inputs:
    """Use verified dated local history first, then bounded official requests.

    Recovered dates are historical data, never retroactive first-seen snapshots.
    Cache successful exact-date responses across runs so a temporary outage or
    budget limit does not force the next attempt to start again.
    """
    def __init__(self, db=DATABASE, fetcher=None):
        self.calls = fetcher or Fetcher()
        self.errors = {}
        self.history = {}
        self.months = set()
        self.db = db
        if db.exists():
            with sqlite3.connect('file:'+str(db)+'?mode=ro',uri=True) as con:
                for field,(metric,provider,unit,scope,base) in FIELDS.items():
                    rows = con.execute('SELECT observation_date,value,source_url,fetched_at FROM observations '
                        'WHERE metric_id=? AND provider=? AND unit=? AND scope=?',
                        (metric,provider,unit,scope))
                    for d,v,uri,t in rows:
                        try:
                            item = dict(field=field,session_date=d,observed_date=d,value=v,
                                provider=provider,unit=unit,source_url=uri,
                                known_at_utc=dt.datetime.fromisoformat(t).astimezone(dt.timezone.utc).isoformat(),
                                provenance='validated_history')
                            self.history[field,d] = valid_evidence(item,field,d,utcnow())
                        except (ValueError,TypeError,KeyError):
                            pass

    def path(self, field, day):
        return EV / field / (day+'.json')

    def cached(self,field,day):
        path = self.path(field,day)
        if path.exists():
            return valid_evidence(read(path),field,day,utcnow())
        return self.history.get((field,day))

    def save(self,field,day,provider,unit,val,meta,**extra):
        item = dict(field=field,session_date=day,observed_date=day,value=val,
                    provider=provider,unit=unit,provenance='official_dated_response',
                    known_at_utc=meta['fetched_at_utc'],source_url=meta['source_url'],
                    response_sha256=meta['response_sha256'])
        item.update(extra)
        valid_evidence(item,field,day,utcnow())
        path = self.path(field,day)
        atomic(path,item,once=True)
        return self.cached(field,day)

    def fetch(self,field,day):
        if field == 'price':
            month = day[:7]
            if month in self.months:
                raise ValueError('official_close_missing_in_month')
            self.months.add(month)
            uri = source_url(PRICE_URL,response='json',date=month.replace('-','')+'01')
            raw,meta = self.calls.get(uri,uri)
            through = completed_through(timestamp(meta['fetched_at_utc']))
            prices = fmtqik_month(json.loads(raw),month)
            for d,r in sorted(prices.items()):
                if d <= through:
                    self.save('price',d,'TWSE','points',r['value'],meta)
            result = self.cached(field,day)
            if result is None:
                raise ValueError('requested_official_close_missing')
            return result
        if field in ('margin','cash'):
            arg = day.replace('-','')
            uri = (source_url(MARGIN_URL,date=arg,selectType='ALL',response='json') if field=='margin'
                else source_url(CASH_URL,dayDate=arg,type='day',response='json'))
            raw,meta = self.calls.get(uri,uri)
            parsed = (parse_margin if field=='margin' else parse_cash)(json.loads(raw),day[:7])
            if len(parsed)!=1 or parsed[0]['date']!=day or parsed[0]['unit']!='TWD':
                raise ValueError('official_report_wrong_date_or_unit')
            return self.save(field,day,'TWSE','TWD',parsed[0]['value'],meta)
        if field == 'tx':
            uri = source_url(TX_URL,queryDate=day.replace('-','/'),commodityId='TXF',queryType='1')
            raw,meta = self.calls.get(uri,uri)
            row = extract_tx(raw,day,uri)
            if row['date'] != day:
                raise ValueError('TXF_wrong_session')
            return self.save(field,day,'TAIFEX','contracts',
                {'net':row['value'],'long':row['long_oi'],'short':row['short_oi']},meta)
        if field in ('fx','hy','vix'):
            key = os.getenv('FRED_API_KEY','').strip()
            if not key:
                raise ValueError('FRED_API_KEY_unconfigured')
            cut = (dt.date.fromisoformat(day)-DAY).isoformat()
            uri = source_url(FRED_API,series_id=FRED[field],api_key=key,file_type='json',
                realtime_start=cut,realtime_end=cut,observation_end=cut,
                observation_start=(dt.date.fromisoformat(day)-dt.timedelta(days=40)).isoformat())
            raw,meta = self.calls.get(uri,'https://fred.stlouisfed.org/series/'+FRED[field])
            selected = select_vintage(raw,field,day)
            val = selected.pop('value')
            return self.save(field,day,'FRED/ALFRED','TWD/USD' if field=='fx' else 'index' if field=='vix' else 'percent',
                             val,meta,**selected)
        raise ValueError('unknown_input_field')

    def get(self,field,day,fetch=True):
        try:
            value = self.cached(field,day)
            if value is not None or not fetch or field+':'+day in self.errors:
                return value
            return self.fetch(field,day)
        except (ValueError,KeyError,TypeError,OSError,RuntimeError) as exc:
            self.errors[field+':'+day] = safe_error(exc)
            return None


def model_rows(inputs, dates, at):
    if len(dates)!=WINDOW or dates != sorted(set(dates)) or set(inputs)!=set(dates):
        raise ValueError('warmup_incomplete_or_duplicate_sessions')
    rows = []
    for d in dates:
        evidence = inputs[d]
        for field,item in evidence.items():
            valid_evidence(item,field,d,at)
        if 'price' not in evidence:
            raise ValueError('missing_official_price_in_warmup:'+d)
        val = lambda k: evidence.get(k,{}).get('value')
        tx = val('tx') or {}
        rows.append(dict(date=d,taiex_price_index_close=val('price'),
            margin_balance_twd=val('margin'),cash_institutional_net_twd=val('cash'),
            tx_oi_net_contracts=tx.get('net'),tx_oi_long_contracts=tx.get('long'),
            tx_oi_short_contracts=tx.get('short'),
            us_previous_dated_observations={k:{'value':val(k)} for k in ('fx','hy','vix')}))
    return rows


def gather_inputs(anchor,days,source):
    dates = sessions_through(dt.date.fromisoformat(anchor),WINDOW,days)
    if len(dates)!=WINDOW or dates[-1]!=anchor:
        raise ValueError('official_calendar_warmup_incomplete')
    inputs = {d:{} for d in dates}
    def add(field,d,fetch=True):
        item=source.get(field,d,fetch)
        if item is not None:
            inputs[d][field]=item
    # Only the actually used factor dates must be complete. Backfill missing
    # mandatory inputs, rather than requiring fresh snapshots for all 23 days.
    # All 23 dates must correspond to official completed trading sessions.
    for d in reversed(dates):
        add('price',d)
        for field in ('margin','cash'):
            add(field,d,False)
    signal = dates[-3]
    for d in (dates[0],signal):
        add('margin',d)
        for field in ('fx','hy'):
            add(field,d)
    for d in dates[-7:-2]:
        add('cash',d)
    add('tx',signal)
    add('vix',signal)
    return dates,inputs


def research_record(anchor,days,source,spec,digest,distributions):
    dates,inputs=gather_inputs(anchor,days,source)
    computed=utcnow()
    rows=model_rows(inputs,dates,computed)
    features=prepare(rows)[-3]
    magnitude=score(features,distributions)
    if magnitude is None:
        raise ValueError('fewer_than_five_frozen_features')
    return dict(version=VERSION,kind='historical_warmstart_research',date=anchor,
        computed_at_utc=computed.isoformat(),warmup_session_dates=dates,inputs=inputs,
        inputs_sha256=sha(canonical(inputs)),signal_observed_session=dates[-3],
        model_feature_values=features,valid_factors=len(features),score=magnitude,
        price_only_outcome_baseline=rows[-1]['taiex_price_index_close'],
        protocol_sha256=digest,not_a_prospective_prediction=True)


def audit_research(rec,days,digest,distributions):
    dates=sessions_through(dt.date.fromisoformat(rec['date']),WINDOW,days)
    at=timestamp(rec['computed_at_utc'])
    if (rec['version']!=VERSION or rec['kind']!='historical_warmstart_research'
            or rec['protocol_sha256']!=digest or rec['warmup_session_dates']!=dates
            or rec['signal_observed_session']!=dates[-3] or rec['inputs_sha256']!=sha(canonical(rec['inputs']))
            or rec['not_a_prospective_prediction'] is not True or rec['date']>completed_through(at) or at>utcnow()):
        raise ValueError('warmstart_research_identity_or_clock')
    rows=model_rows(rec['inputs'],dates,at)
    feat=prepare(rows)[-3]
    magnitude=score(feat,distributions)
    if (magnitude is None or rec['score']!=magnitude or rec['model_feature_values']!=feat
            or rec['valid_factors']!=len(feat) or rec['price_only_outcome_baseline']!=rows[-1]['taiex_price_index_close']):
        raise ValueError('warmstart_research_value_mismatch')
    return rec


def create_forecast(now,anchor,next_day,days,source,spec,digest,distributions,research=None):
    rec=research if research is not None else research_record(anchor,days,source,spec,digest,distributions)
    audit_research(rec,days,digest,distributions)
    if rec['date']!=anchor:
        raise ValueError('forecast_research_wrong_anchor')
    dates,inputs=rec['warmup_session_dates'],rec['inputs']
    features,magnitude=rec['model_feature_values'],rec['score']
    # Refresh the real clock AFTER all inputs have been collected.
    created=utcnow()
    a,n,eligible=window(created,days)
    if (not eligible or (a,n)!=(anchor,next_day) or created<timestamp(spec['freeze_at_utc'])):
        raise ValueError('capture_finished_after_deadline_or_before_freeze')
    rows=model_rows(inputs,dates,created)
    result = {'version':VERSION,'kind':'prospective_research_warmstart',
              'forecast_session':anchor,'next_session':next_day,
              'started_at_utc':now.isoformat(),'created_at_utc':created.isoformat(),
              'capture_deadline_taipei':moment(next_day,BEFORE_OPEN).isoformat(),
              'github_run_id':os.getenv('GITHUB_RUN_ID','local'),
              'signal_observed_session':dates[-3],'signal_lag_taiwan_sessions':2,
              'warmup_session_dates':dates,'warmup_sessions':WINDOW,
              'warmup_uses_historical_data':True,'inputs':inputs,'inputs_sha256':sha(canonical(inputs)),
              'model_feature_values':features,'valid_factors':len(features),
              'score':magnitude,'threshold':spec['threshold'],'research_alert':magnitude>=spec['threshold'],
              'price_only_outcome_baseline':rows[-1]['taiex_price_index_close'],
              'protocol_sha256':digest,'source_release_minute_certified':False,
              'independent_validation_passed':False,'not_an_executable_trade':True}
    audit_forecast(result,days,spec,digest,distributions)
    return result


def audit_forecast(pred,days,spec,digest,distributions):
    anchor=pred['forecast_session']
    created=timestamp(pred['created_at_utc'])
    started=timestamp(pred['started_at_utc'])
    a,n,eligible=window(created,days)
    dates=sessions_through(dt.date.fromisoformat(anchor),WINDOW,days)
    if (pred['version']!=VERSION or pred['kind']!='prospective_research_warmstart'
            or pred['protocol_sha256']!=digest or not eligible or a!=anchor or n!=pred['next_session'] or created>utcnow()
            or started>created or started<timestamp(spec['freeze_at_utc'])
            or started<moment(anchor,AFTER_CLOSE) or pred['capture_deadline_taipei']!=moment(n,BEFORE_OPEN).isoformat()
            or pred['warmup_session_dates']!=dates or pred['warmup_sessions']!=WINDOW
            or pred['signal_observed_session']!=dates[-3] or pred['signal_lag_taiwan_sessions']!=2
            or pred['inputs_sha256']!=sha(canonical(pred['inputs']))
            or pred['threshold']!=spec['threshold']
            or pred['warmup_uses_historical_data'] is not True
            or pred['source_release_minute_certified'] is not False
            or pred['independent_validation_passed'] is not False
            or pred['not_an_executable_trade'] is not True):
        raise ValueError('forecast_identity_clock_or_protocol_mismatch')
    rows=model_rows(pred['inputs'],dates,created)
    feat=prepare(rows)[-3]
    magnitude=score(feat,distributions)
    if (magnitude is None or pred['model_feature_values']!=feat or pred['score']!=magnitude
            or pred['research_alert'] is not (magnitude>=spec['threshold'])
            or pred['valid_factors']!=len(feat)
            or pred['price_only_outcome_baseline']!=rows[-1]['taiex_price_index_close']):
        raise ValueError('forecast_score_or_baseline_mismatch')
    return pred


def outcome(pred,horizon,days,source,now):
    dates=next_sessions(pred['forecast_session'],horizon,days)
    if len(dates)!=horizon or dates[-1]>completed_through(now):
        return None
    evidence=[source.get('price',d) for d in dates]
    if any(v is None for v in evidence):
        return None
    created=utcnow()
    if any(timestamp(e['known_at_utc'])<=timestamp(pred['created_at_utc']) for e in evidence):
        raise ValueError('target_evidence_predates_forecast')
    baseline=pred['price_only_outcome_baseline']
    prices=[e['value'] for e in evidence]
    worst=round(100*(min(prices)/baseline-1),5)
    end=round(100*(prices[-1]/baseline-1),5)
    # Use official completed closes, not fabricated or backfilled predictions.
    return dict(version=VERSION,forecast_session=pred['forecast_session'],horizon=horizon,
        created_at_utc=created.isoformat(),forecast_sha256=sha(canonical(pred)),
        protocol_sha256=pred['protocol_sha256'],forward_session_dates=dates,official_close_evidence=evidence,
        event_cutoff_pct=HORIZONS[horizon],event_occurred=worst<=HORIZONS[horizon],
        worst_forward_close_drawdown_pct=worst,terminal_forward_price_return_pct=end,
        not_an_executable_trade=True)


def audit_outcome(result,pred,days):
    h=result['horizon'];d=pred['forecast_session']
    dates=next_sessions(d,h,days)
    created=timestamp(result['created_at_utc'])
    if (h not in HORIZONS or result['version']!=VERSION or result['forecast_session']!=d
            or result['forecast_sha256']!=sha(canonical(pred))
            or result['protocol_sha256']!=pred['protocol_sha256']
            or result['forward_session_dates']!=dates or len(dates)!=h
            or len(result['official_close_evidence'])!=h or created<moment(dates[-1],CLOSE_REPORT) or created>utcnow()
            or result['not_an_executable_trade'] is not True):
        raise ValueError('outcome_identity_or_maturity')
    prices=[]
    for day,item in zip(dates,result['official_close_evidence']):
        valid_evidence(item,'price',day,created)
        if timestamp(item['known_at_utc'])<=timestamp(pred['created_at_utc']):
            raise ValueError('outcome_known_before_prediction')
        prices.append(item['value'])
    base=pred['price_only_outcome_baseline']
    worst=round(100*(min(prices)/base-1),5)
    terminal=round(100*(prices[-1]/base-1),5)
    cutoff=HORIZONS[h]
    if (result['event_cutoff_pct']!=cutoff or result['event_occurred'] is not (worst<=cutoff)
            or result['worst_forward_close_drawdown_pct']!=worst or result['terminal_forward_price_return_pct']!=terminal):
        raise ValueError('outcome_calculation_mismatch')
    return dict(date=d,end=dates[-1],alert=pred['research_alert'],event=result['event_occurred'])


def existing_forecasts(days=None):
    days=days if days is not None else calendar()
    spec,digest=protocol()
    distributions=frozen_distributions()
    result=[]
    for path in sorted(PRED.glob('*.json')):
        pred=audit_forecast(read(path),days,spec,digest,distributions)
        if path.stem!=pred['forecast_session']:
            raise ValueError('forecast_filename_mismatch')
        result.append(pred)
    return result


def report_horizons(forecasts,days):
    byday={p['forecast_session']:p for p in forecasts}
    groups={h:[] for h in TARGETS}
    for path in sorted(OUT.glob('*.json')):
        result=read(path)
        d,h=result['forecast_session'],result['horizon']
        if path.name!=f'{d}_{h}d.json' or d not in byday:
            raise ValueError('outcome_without_matching_prediction')
        groups[h].append(audit_outcome(result,byday[d],days))
    return {str(h)+'d':{
        'all_overlapping':metrics(rows),'nonoverlapping':metrics(nonoverlap(rows)),
        'minimum_nonoverlapping':30,'remaining_nonoverlapping':max(0,30-len(nonoverlap(rows))),
        'pending':len(forecasts)-len(rows),
        'first_possible_maturity_session':min((dates[-1] for p in forecasts
            if not (OUT/f"{p['forecast_session']}_{h}d.json").exists()
            and len(dates:=next_sessions(p['forecast_session'],h,days))==h),default=None)}
        for h,rows in groups.items()}


def audit_daily(item,days):
    day=item['session_date']
    recorded=timestamp(item['recorded_at_utc'])
    nxt=next_sessions(day,1,days)
    if (item['version']!=VERSION or not nxt or item['next_session']!=nxt[0]
            or recorded<moment(day,AFTER_CLOSE) or recorded>utcnow()
            or set(item['sources'])!={'price','margin','cash','tx'}
            or item['sources_sha256']!=sha(canonical(item['sources']))):
        raise ValueError('daily_record_identity')
    timely=recorded<moment(nxt[0],BEFORE_OPEN)
    if item['capture_kind']!=('actual_preopen_official_market_record' if timely else 'historically_recovered_official_market_record'):
        raise ValueError('daily_record_clock')
    for field,evidence in item['sources'].items():
        valid_evidence(evidence,field,day,recorded)
    return timely


def daily_records(days):
    result={}
    for path in sorted(DAILY.glob('*.json')):
        item=read(path)
        if path.stem!=item['session_date']:
            raise ValueError('daily_record_filename')
        result[path.stem]=audit_daily(item,days)
    return result


def capture_daily(day,days,source):
    path=DAILY/(day+'.json')
    if path.exists():
        return
    nxt=next_sessions(day,1,days)
    if not nxt:
        return
    inputs={k:source.get(k,day) for k in ('price','margin','cash','tx')}
    now=utcnow()
    if all(inputs.values()) and now>=moment(day,AFTER_CLOSE):
        obj=dict(version=VERSION,session_date=day,recorded_at_utc=now.isoformat(),next_session=nxt[0],
            capture_kind='actual_preopen_official_market_record' if now<moment(nxt[0],BEFORE_OPEN)
                else 'historically_recovered_official_market_record',sources=inputs,
            sources_sha256=sha(canonical(inputs)))
        audit_daily(obj,days)
        atomic(path,obj,once=True)


def main():
    spec,digest=protocol()
    days=calendar()
    start=utcnow()
    anchor,nxt,eligible=window(start,days)
    forecasts=existing_forecasts(days)
    source=Inputs()
    distributions=frozen_distributions()
    path=PRED/(anchor+'.json')
    state='captured' if path.exists() else 'waiting_for_valid_inputs' if eligible else 'outside_capture_window'
    errors={}
    # Warm-up/research is available even after a missed issuance window.
    # An independently calculated research score is explicitly NOT a prediction.
    research=None
    prior=read(STATUS) if STATUS.exists() else {}
    if not path.exists():
        try:
            candidate=prior.get('research_reconstruction')
            if candidate and candidate.get('date')==anchor:
                research=audit_research(candidate,days,digest,distributions)
            else:
                research=research_record(anchor,days,source,spec,digest,distributions)
                audit_research(research,days,digest,distributions)
        except (ValueError,KeyError,TypeError,OSError,RuntimeError) as exc:
            errors['research']=safe_error(exc)
    if eligible and not path.exists() and research is not None:
        try:
            pred=create_forecast(start,anchor,nxt,days,source,spec,digest,distributions,research)
            atomic(path,pred,once=True)
            forecasts=existing_forecasts(days)
            state='captured'
        except (ValueError,KeyError,TypeError,OSError,RuntimeError) as exc:
            errors['forecast']=safe_error(exc)
    # Recover the daily official record even after the forecast deadline.
    # Only actual pre-open captures can be qualified as such.
    daily=DAILY/(anchor+'.json')
    if not daily.exists():
        capture_daily(anchor,days,source)
        if not daily.exists():
            errors['daily_market_record']='Incomplete dated Taiwan official market record; will retry.'
    archived_daily=daily_records(days)
    first_due=window(timestamp(spec['freeze_at_utc']),days)[0]
    missed_daily=[d.isoformat() for d,is_open in sorted(days.items()) if is_open and first_due<=d.isoformat()<anchor
                  and d.isoformat() not in archived_daily]
    # At most one older missing daily market record per run, after the new score.
    if missed_daily:
        capture_daily(missed_daily[0],days,source)
        archived_daily=daily_records(days)
    for pred in forecasts:
        for h in TARGETS:
            target=OUT/f"{pred['forecast_session']}_{h}d.json"
            if target.exists():
                continue
            result=outcome(pred,h,days,source,utcnow())
            if result:
                audit_outcome(result,pred,days)
                atomic(target,result,once=True)
    horizons=report_horizons(forecasts,days)
    latest=forecasts[-1] if forecasts else None
    captured={p['forecast_session'] for p in forecasts}
    missed=[d.isoformat() for d,opened in sorted(days.items()) if opened and first_due<=d.isoformat()<anchor
            and d.isoformat() not in captured]
    if not eligible and anchor not in captured:
        missed.append(anchor)
    status=dict(schema_version=2,version=VERSION,checked_at_utc=utcnow().isoformat(),
        github_run_id=os.getenv('GITHUB_RUN_ID','local'),protocol_sha256=digest,
        status=state,anchor_session=anchor,next_session=nxt,
        capture_deadline_taipei=moment(nxt,BEFORE_OPEN).isoformat(),inside_capture_window=eligible,
        daily_market_record_present=daily.exists(),daily_market_records=len(archived_daily),
        preopen_daily_market_records=sum(archived_daily.values()),
        recovered_daily_market_records=sum(not v for v in archived_daily.values()),
        warmup_required_sessions=WINDOW,warmup_complete=bool(latest or research),
        research_reconstruction=research if not path.exists() else None,
        latest_research_session=anchor if research is not None or path.exists() else latest['forecast_session'] if latest else None,
        latest_prediction_session=latest['forecast_session'] if latest else None,
        latest_prediction_created_at_utc=latest['created_at_utc'] if latest else None,
        latest_valid_factors=research['valid_factors'] if research is not None else latest['valid_factors'] if latest else None,
        predictions=len(forecasts),outcomes=sum(x['all_overlapping']['samples'] for x in horizons.values()),
        missed_sessions_after_first_prediction=missed,horizons=horizons,
        research_use_requires_forward_validation=False,independent_validation_passed=False,
        production_scoring_authorized=False,requests=source.calls.total,errors=dict(errors,**source.errors),
        calendar_coverage_end=max(days).isoformat(),
        schedule_delivery_guaranteed=False,limitations=[
            'Historical warm-up rows do not count as independent prospective predictions.',
            'Actual issuance must precede the next official trading session; missed predictions are never backdated.',
            'Only completed official closing prices settle each horizon; overlapping and nonoverlapping cohorts remain separate.',
            'Thirty nonoverlapping matured samples per horizon is a review floor, not automatic certification.',
            'The original model, thresholds and research-only status remain unchanged.'])
    atomic(STATUS,status)
    print('WARMSTART_FORWARD',state,anchor,'predictions',len(forecasts),'matured',status['outcomes'],
          'daily',daily.exists(),'requests',status['requests'],'errors',status['errors'],flush=True)


if __name__=='__main__':
    try:
        main()
    except Exception as exc:
        error=safe_error(exc)
        atomic(STATUS,dict(schema_version=2,version=VERSION,status='audit_failed',
            checked_at_utc=utcnow().isoformat(),github_run_id=os.getenv('GITHUB_RUN_ID','local'),
            errors={'audit':error},research_use_requires_forward_validation=False,
            independent_validation_passed=False,production_scoring_authorized=False))
        print('WARMSTART_FORWARD audit_failed',error,flush=True)
        raise SystemExit(1)
