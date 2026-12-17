import datetime as dt
import json
import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from global_score_warmup import parse, merge, validate, SERIES
from scores import rate_change_signal

class GlobalScoreWarmupTests(unittest.TestCase):
    def test_only_pre_window_observations_merge(self):
        # Test-only observations; no values from this fixture are persisted.
        first={'us10y':'2023-11-13','nfci':'2023-11-17'}
        base={k:{'history':[{'date':d,'value':4.5 if k=='us10y' else -.4}]}
              for k,d in first.items()}
        rows=[{'date':(dt.date(2023,7,20)+dt.timedelta(days=i)).isoformat(),'value':3+i/100}
              for i in range(115)]
        obj={'schema_version':1,'point_in_time_certified':False,'series':{}}
        for k,(sid,start,n) in SERIES.items():
            end=(dt.date.fromisoformat(first[k])-dt.timedelta(days=1)).isoformat()
            obj['series'][k]={'series_id':sid,'source_url':'https://fred.stlouisfed.org/series/'+sid,
                'start':start,'end':end,'history':rows if k=='us10y' else [{'date':'2023-11-10','value':-.35}],
                'response_sha256':'a'*64}
        out=merge(base,obj)
        self.assertEqual(len(base['us10y']['history']),1)
        self.assertEqual(out['us10y']['history'][-1],base['us10y']['history'][0])
        self.assertIsNotNone(rate_change_signal({'value':4.5,'date':first['us10y'],'history':out['us10y']['history']}))
        obj['series']['us10y']['history'].append({'date':first['us10y'],'value':1})
        with self.assertRaises(ValueError):validate(obj,base)

    def test_FRED_missing_values_and_wrong_dates(self):
        raw=json.dumps({'observations':[{'date':'2023-11-09','value':'4.5'},
                                       {'date':'2023-11-10','value':'.'}]}).encode()
        self.assertEqual(parse(raw,'2023-11-01','2023-11-12'),[{'date':'2023-11-09','value':4.5}])
        with self.assertRaises(ValueError):parse(raw,'2023-11-01','2023-11-08')
