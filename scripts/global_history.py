"""Descriptive global prototype reconstruction, separate from issued scores/PIT."""
import bisect
import datetime as dt
import hashlib
import json
import math
import os
import urllib.parse
import urllib.request
from pathlib import Path
from scores import score_group, GLOBAL_MODEL_ID
from us_breadth_history import load_archive, HISTORY
from global_score_warmup import ensure as ensure_warmup, merge as merge_warmup, ARCHIVE as WARMUP
ROOT=Path(__file__).resolve().parents[1]
ARCHIVE=ROOT/'storage/historical_nasdaq100.json'
OUT=ROOT/'docs/global_history.json'

def parse_observations(obj):
    points=[];seen=set()
    for row in obj['observations']:
        date=row['date'];dt.date.fromisoformat(date)
        if date in seen:raise ValueError('duplicate_index_date')
        seen.add(date)
        if row.get('value') in (None,'.',''):continue
        value=float(row['value'])
        if not math.isfinite(value) or value<=0:raise ValueError('invalid_index_price')
        points.append({'date':date,'value':value})
    if points!=sorted(points,key=lambda x:x['date']):raise ValueError('unsorted_index_dates')
    return points

def collect():
    if ARCHIVE.exists():return
    key=os.environ.get('FRED_API_KEY','').strip()
    if not key:raise ValueError('FRED_API_KEY_required_for_initial_index_archive')
    params={'series_id':'NASDAQ100','api_key':key,'file_type':'json',
            'observation_start':'2022-11-01','observation_end':'2026-10-30'}
    url='https://api.stlouisfed.org/fred/series/observations?'+urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url,timeout=30) as r:raw=r.read(2000000)
    except Exception as exc:
        raise RuntimeError('FRED_index_request_failed:'+type(exc).__name__) from None
    points=parse_observations(json.loads(raw))
    if not points or points[0]['date']>'2022-11-10' or points[-1]['date']!='2026-10-30':raise ValueError('index_archive_incomplete')
    ARCHIVE.write_text(json.dumps({'series_id':'NASDAQ100','source_url':'https://fred.stlouisfed.org/series/NASDAQ100',
        'retrieved_at_utc':dt.datetime.now(dt.timezone.utc).isoformat(),
        'response_sha256':hashlib.sha256(raw).hexdigest(),'history':points,
        'warmup_note':'One preceding year for rolling-high calculation; displayed period remains three years.',
        'point_in_time_certified':False},ensure_ascii=False,indent=2)+'\n')

def at_or_before(points,date,max_age):
    dates=[p['date'] for p in points];i=bisect.bisect_right(dates,date)-1
    if i<0:return None
    p=points[i]
    return p if (dt.date.fromisoformat(date)-dt.date.fromisoformat(p['date'])).days<=max_age else None

def reconstruct(sessions,factors,index,breadth=None):
    records=[]
    breadth_rows={p["date"]:p for p in (breadth or [])}
    for date in sessions:
        metrics={};quality={'metrics':{}}
        for key in ('hy','ig','vix','nfci'):
            p=at_or_before(factors[key]['history'],date,21 if key=='nfci' else 7)
            if p:metrics[key]={'value':p['value'],'date':p['date']};quality['metrics'][key]={'quality':'pass'}
        rate_points=factors.get('us10y',{}).get('history',[])
        rate=at_or_before(rate_points,date,7)
        if rate:
            metrics['us10y']={'value':rate['value'],'date':rate['date'],'history':[p for p in rate_points if p['date']<=date]}
            quality['metrics']['us10y']={'quality':'pass'}
        current=at_or_before(index,date,7)
        lower=(dt.date.fromisoformat(date)-dt.timedelta(days=365)).isoformat()
        window=[p['value'] for p in index if lower<=p['date']<=date]
        # A partial initial year cannot masquerade as a one-year high.
        if current and window and index[0]['date']<=lower:
            high=max(window);metrics['indices']={'drawdown_pct':round(100*(high-current['value'])/high,2),'date':current['date']}
            quality['metrics']['indices']={'quality':'pass'}
        # Match the last US index observation date exactly. No carry across
        # a missing trading day; weekends/US holidays naturally use the
        # prior US observation in this descriptive (not PIT) reconstruction.
        b=breadth_rows.get(current['date']) if current else None
        if b is not None and current['date']<=date:
            metrics['breadth']={'value':b['value'],'date':b['date'],'unit':'%',
                                'breadth_measure':'sp500_above_sma50','provider':'Third Moment Analytics / TradingView（歷史）'}
            quality['metrics']['breadth']={'quality':'pass'}
        row=score_group('global',metrics,quality)
        used=sum(c['weight'] for c in row['components'] if c['eligible'])
        for c in row['components']:
            c['contribution']=c['signal']*c['weight']/used if c['eligible'] else None
            c['effective_weight']=c['weight']/used if c['eligible'] else 0
            c['observed_date']=metrics.get(c['metric'],{}).get('date')
        records.append(dict(row,date=date,status='descriptive_reconstruction' if row['score'] is not None else 'insufficient_coverage'))
    return records

def main():
    collect()
    paths=['storage/historical_fred_factors.json','storage/historical_nasdaq100.json','storage/phase4_publication_aware_panel.json']
    blobs=[(ROOT/p).read_bytes() for p in paths];factors,index,panel=map(json.loads,blobs)
    archive=load_archive(ROOT)
    if archive:
        paths.append(str(HISTORY));blobs.append((ROOT/HISTORY).read_bytes())
    warmup=ensure_warmup(factors['series'],ROOT)
    if warmup:
        paths.append(str(WARMUP));blobs.append((ROOT/WARMUP).read_bytes())
    records=reconstruct([r['date'] for r in panel['rows']],merge_warmup(factors['series'],warmup),index['history'],
                        archive['rows'] if archive else None)
    report={'schema_version':1,'model_id':GLOBAL_MODEL_ID+'_descriptive',
            'generated_at_utc':dt.datetime.now(dt.timezone.utc).isoformat(),
            'window':[records[0]['date'],records[-1]['date']],
            'sessions':len(records),'valid_scores':sum(r['score'] is not None for r in records),
            'full_coverage_scores':sum(r['coverage']==1 and r['score'] is not None for r in records),
            'breadth_eligible_sessions':sum(any(c['metric']=='breadth' and c['eligible'] for c in r['components']) for r in records),
            'maximum_coverage':max((r['coverage'] for r in records),default=0),
            'breadth_archive_id':archive['archive_id'] if archive else None,
            'pre_window_fred_warmup':{k:len(v['history']) for k,v in warmup['series'].items()} if warmup else None,
            'input_sha256':{p:hashlib.sha256(b).hexdigest() for p,b in zip(paths,blobs)},
            'records':records,'point_in_time_certified':False,'formal_model_validated':False,
            'limitations':['Descriptive observation-date reconstruction, not an issued historical forecast or PIT backtest.',
                'Historical FRED values may include later revisions. NASDAQ100 is sourced from Nasdaq via FRED; live prototype uses Yahoo Nasdaq 100.',
                'Global v3 retains all v2 weights and uses 100 minus the S&P 500 above-SMA50 percentage for the existing 10% breadth weight. Historical source Third Moment (publisher-reported date-specific membership); live source DeanFi/Yahoo. They remain separate. Coverage is 100% only when all seven inputs qualify.',
                'Historical breadth is a descriptive vendor archive, not independently certified constituent-by-constituent or exact-release-time history. Any unavailable pre-window FRED warmup observations remain missing.',
                'One warm-up year of index closes is used only for the rolling high. Missing/stale factors retain null scores.']}
    OUT.write_text(json.dumps(report,ensure_ascii=False,separators=(',',':'))+'\n')
    print('GLOBAL_HISTORY',len(records),'sessions',report['valid_scores'],'valid scores; descriptive only')
if __name__=='__main__':main()
