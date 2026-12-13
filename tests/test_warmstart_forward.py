"""No external requests; history warm-up is never counted as new predictions."""
import copy
import datetime as dt
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import warmstart_forward as warm
from phase5_forward_capture import canonical, sha
from phase5_forward_ledger import frozen_distributions
from evaluate_forward import nonoverlap

UTC=dt.timezone.utc
DAY='2026-12-11'
NOW=dt.datetime(2026,12,13,14,0,tzinfo=UTC)
NEXT='2026-12-14'

def dt_tw(s):
    return dt.datetime.fromisoformat(s).replace(tzinfo=warm.TZ).astimezone(UTC)

def item(field,day,value,at=None):
    at=at or warm.moment(day,dt.time(21)).astimezone(UTC)
    base=dict(field=field,session_date=day,observed_date=day,value=value,known_at_utc=at.isoformat(),
              provenance='official_dated_response',response_sha256='a'*64)
    if field in warm.FIELDS:
        _,provider,unit,_,url=warm.FIELDS[field]
        base.update(provider=provider,unit=unit,source_url=url+'?date='+day)
    elif field=='tx':
        base.update(provider='TAIFEX',unit='contracts',source_url=warm.TX_URL+'?date='+day)
    else:
        cutoff=(dt.date.fromisoformat(day)-warm.DAY)
        observation=(cutoff-dt.timedelta(days=8 if field=='fx' else 0)).isoformat()
        if field=='fx':
            # Choose the most recent previous eligible H.10 date.
            while warm.source_eligibility(field,observation)[0]>=warm.moment(day,dt.time(16)):
                observation=(dt.date.fromisoformat(observation)-warm.DAY).isoformat()
        base.update(provider='FRED/ALFRED',unit='test',series_id=warm.FRED[field],
            asof_us_calendar_date=cutoff.isoformat(),observed_date=observation,
            source_url='https://fred.stlouisfed.org/series/'+warm.FRED[field])
    return base

class Fixture:
    calls=type('Calls',(),{'total':0})()
    def __init__(self,missing=()):
        self.missing=set(missing)
    def get(self,field,day,fetch=True):
        if (field,day) in self.missing:return None
        i=dt.date.fromisoformat(day).toordinal()%40
        values={'price':38000+i*10,'cash':-30000000000.0,'margin':400000000000-i*100000000,
                'tx':{'long':12000,'short':110000,'net':-98000},
                'fx':32+i/100,'hy':3.2+i/100,'vix':25.0}
        return item(field,day,values[field])

class WarmstartTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.days=warm.calendar()
        cls.dist=frozen_distributions()
        cls.spec={'freeze_at_utc':(NOW-dt.timedelta(hours=1)).isoformat(),'threshold':63.91871}
        cls.digest='b'*64

    def pred(self,source=None):
        with patch.object(warm,'utcnow',return_value=NOW):
            return warm.create_forecast(NOW,DAY,NEXT,self.days,source or Fixture(),self.spec,self.digest,self.dist)

    def test_frozen_original_unchanged(self):
        spec,_=warm.protocol()
        self.assertEqual(spec['threshold'],63.91871)
        self.assertFalse(spec['research_use_requires_forward_validation'])
        self.assertFalse(spec['production_scoring_authorized'])

    def test_window_same_day_next_morning_and_weekend(self):
        for when in ['2026-12-11T20:00','2026-12-12T03:00','2026-12-13T22:00','2026-12-14T08:29:59']:
            self.assertEqual(warm.window(dt_tw(when),self.days),(DAY,NEXT,True))
        self.assertEqual(warm.window(dt_tw('2026-12-14T08:30'),self.days),(DAY,NEXT,False))
        self.assertEqual(warm.window(dt_tw('2026-12-14T19:59'),self.days),(DAY,NEXT,False))
        self.assertEqual(warm.window(dt_tw('2026-12-14T20:00'),self.days),('2026-12-14','2026-12-15',True))

    def test_official_holiday_not_counted(self):
        days=dict(self.days)
        days[dt.date(2026,12,14)]=False
        self.assertEqual(warm.window(dt_tw('2026-12-14T22:00'),days),(DAY,'2026-12-15',True))
        self.assertEqual(warm.next_sessions(DAY,2,days),['2026-12-15','2026-12-16'])

    def test_23_historical_sessions_instant_warmstart(self):
        p=self.pred()
        self.assertEqual(p['warmup_sessions'],23)
        self.assertEqual(p['warmup_session_dates'][0],'2026-11-11')
        self.assertEqual(p['signal_observed_session'],'2026-12-09')
        self.assertEqual(p['forecast_session'],DAY)
        self.assertEqual(p['created_at_utc'],NOW.isoformat())
        self.assertTrue(p['warmup_uses_historical_data'])
        self.assertEqual(p['valid_factors'],6)

    def test_failed_first_seen_days_do_not_block_research(self):
        with patch.object(warm,'utcnow',return_value=dt_tw('2026-12-14T10:00')):
            rec=warm.research_record(DAY,self.days,Fixture(),self.spec,self.digest,self.dist)
            self.assertTrue(rec['not_a_prospective_prediction'])
            self.assertEqual(warm.audit_research(rec,self.days,self.digest,self.dist)['date'],DAY)
            with self.assertRaisesRegex(ValueError,'deadline'):
                warm.create_forecast(NOW,DAY,NEXT,self.days,Fixture(),self.spec,self.digest,self.dist,rec)

    def test_one_missing_factor_allowed_two_withhold(self):
        sig='2026-12-09'
        self.assertEqual(self.pred(Fixture((('tx',sig),)))['valid_factors'],5)
        with self.assertRaisesRegex(ValueError,'fewer_than_five'):
            self.pred(Fixture((('tx',sig),('vix',sig))))

    def test_missing_price_never_fabricated(self):
        with self.assertRaisesRegex(ValueError,'missing_official_price'):
            self.pred(Fixture((('price','2026-11-11'),)))

    def test_forecast_audit_detects_tampered_hash_and_future_source(self):
        p=self.pred()
        a=copy.deepcopy(p);a['score']=99
        with self.assertRaises(ValueError):warm.audit_forecast(a,self.days,self.spec,self.digest,self.dist)
        a=copy.deepcopy(p);a['inputs'][DAY]['price']['known_at_utc']=(NOW+warm.DAY).isoformat()
        a['inputs_sha256']=sha(canonical(a['inputs']))
        with self.assertRaisesRegex(ValueError,'future_time'):
            warm.audit_forecast(a,self.days,self.spec,self.digest,self.dist)

    def test_vintage_selects_prior_date_and_buffered_fx(self):
        day='2026-12-09';cut='2026-12-08'
        obj={'realtime_start':cut,'realtime_end':cut,
            'observations':[{'date':'2026-11-27','value':'32.3'},{'date':'2026-12-04','value':'33.0'}]}
        value=warm.select_vintage(canonical(obj),'fx',day)
        self.assertEqual(value['observed_date'],'2026-11-27')
        self.assertEqual(value['value'],32.3)
        obj['observations'].append({'date':'2026-12-09','value':'32.1'})
        with self.assertRaisesRegex(ValueError,'future'):
            warm.select_vintage(canonical(obj),'fx',day)

    def test_maturity_waits_for_exact_official_closes(self):
        pred=self.pred()
        dates=warm.next_sessions(DAY,5,self.days)
        self.assertEqual(dates[-1],'2026-12-18')
        before=warm.moment(dates[-1],dt.time(14,14)).astimezone(UTC)
        self.assertIsNone(warm.outcome(pred,5,self.days,Fixture(),before))
        at=warm.moment(dates[-1],dt.time(22)).astimezone(UTC)
        self.assertIsNone(warm.outcome(pred,5,self.days,Fixture((('price',dates[1]),)),at))
        with patch.object(warm,'utcnow',return_value=at):
            result=warm.outcome(pred,5,self.days,Fixture(),at)
            self.assertEqual(result['forward_session_dates'],dates)
            self.assertEqual(warm.audit_outcome(result,pred,self.days)['end'],dates[-1])
            self.assertIsNone(warm.outcome(pred,20,self.days,Fixture(),at))
            corrupt=copy.deepcopy(result)
            corrupt['official_close_evidence'][0]['known_at_utc']=pred['created_at_utc']
            with self.assertRaises(ValueError):warm.audit_outcome(corrupt,pred,self.days)

    def test_daily_recovered_cannot_claim_preopen(self):
        late=dt_tw('2026-12-14T10:00')
        with tempfile.TemporaryDirectory() as tmp,patch.object(warm,'DAILY',Path(tmp)),patch.object(warm,'utcnow',return_value=late):
            warm.capture_daily(DAY,self.days,Fixture())
            path=Path(tmp)/(DAY+'.json')
            row=json.loads(path.read_bytes())
            self.assertEqual(row['capture_kind'],'historically_recovered_official_market_record')
            self.assertFalse(warm.audit_daily(row,self.days))
            old=path.read_bytes()
            warm.capture_daily(DAY,self.days,Fixture())
            self.assertEqual(path.read_bytes(),old)

    def test_no_overlapping_samples_in_independent_count(self):
        rows=[dict(date='2026-12-11',end='2026-12-18'),dict(date='2026-12-14',end='2026-12-21'),
              dict(date='2026-12-18',end='2026-12-28'),dict(date='2026-12-21',end='2026-12-29')]
        self.assertEqual([r['date'] for r in nonoverlap(rows)],['2026-12-11','2026-12-21'])

    def test_append_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'record.json'
            self.assertTrue(warm.atomic(path,{'value':1},once=True))
            self.assertFalse(warm.atomic(path,{'value':2},once=True))
            self.assertEqual(json.loads(path.read_text()),{'value':1})

if __name__=='__main__':
    unittest.main()
