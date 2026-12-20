"""Formal gate regressions using an immutable V2 forecast in temporary fixtures.

The synthetic authorization and corrupted records below are never written to
the real repository. No API requests, new forecasts or model approval.
"""
import datetime as dt
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from model_gate import (evaluate_gate, evaluate_gate_with_audit, EVIDENCE, PANEL as PANEL_KEY,
                        VINTAGES, SCOPE_EVIDENCE, AUTHORIZATION_SCOPE, AUTHORIZATION_LIMITS,
                        IMPLEMENTATION, implementation_hashes)
from dashboard_scores import calibration_report, reconstruct, PANEL, official_v2_score, v2_score_row
from phase5_forward_capture import verify_frozen, canonical
from phase5_forward_ledger import frozen_distributions
from v2_forecast_gate import CALENDAR, PRED, STATUS, PARENT, EVIDENCE as SOURCE_EVIDENCE, forecast_window
import warmstart_forward as warm

ROOT=Path(__file__).resolve().parents[1]
DAY='2026-12-18'
TARGET='2026-12-21'
NOW='2026-12-20T14:00:00'
PRED_FILE=f'{PRED}/{DAY}.json'
SPEC='docs/phase5_warmstart_protocol.json'
AUTH='docs/production_model_authorization.json'
REPLAY='docs/pit_full_replay_audit.json'


def taipei(value):
    return dt.datetime.fromisoformat(value).replace(tzinfo=warm.TZ)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


class GateTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        original=json.loads((ROOT/PRED_FILE).read_bytes())
        frozen=json.loads((ROOT/PARENT).read_bytes())
        paths=[PARENT,SPEC,PRED_FILE,SCOPE_EVIDENCE,REPLAY,*CALENDAR,*IMPLEMENTATION,
               *frozen['frozen_artifact_sha256'],*(v[0] for v in EVIDENCE.values())]
        for day,fields in original['inputs'].items():
            for key,e in fields.items():
                if e['provenance']=='official_dated_response':
                    paths.append(f'{SOURCE_EVIDENCE}/{key}/{day}.json')
        for p in set(paths):
            target=self.root/p
            target.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(ROOT/p,target)
        self.panel_hash=sha((self.root/PANEL_KEY).read_bytes())
        self.protocol_hash=sha((self.root/PARENT).read_bytes())
        self.v2_hash=sha((self.root/SPEC).read_bytes())
        self.status={
            'schema_version':2,'version':'warmstart_v2','status':'captured','protocol_sha256':self.v2_hash,
            'predictions':1,'latest_prediction_session':DAY,
            'latest_prediction_created_at_utc':original['created_at_utc'],
            'checked_at_utc':(warm.timestamp(original['created_at_utc'])+dt.timedelta(seconds=1)).isoformat(),
        }
        self.write(STATUS,self.status)

    def write(self,path,obj):
        f=self.root/path
        f.parent.mkdir(parents=True,exist_ok=True)
        f.write_bytes(canonical(obj))

    def read(self,path):
        return json.loads((self.root/path).read_bytes())

    def evaluate(self,when=NOW):
        return evaluate_gate(self.root,self.panel_hash,self.protocol_hash,now=taipei(when))

    def check(self,when=NOW):
        return self.evaluate(when)['checks'][-1]

    def certify_fixture(self, **changes):
        hashes={p:sha((self.root/p).read_bytes()) for p in [SCOPE_EVIDENCE,*(v[0] for v in EVIDENCE.values())]}
        auth=dict(schema_version=2,authorization_id='fixture-only',
                  authorized_at_utc='2026-12-20T05:59:00+00:00',
                  authorization_scope=AUTHORIZATION_SCOPE,validation_basis='historical_expanding_window',
                  approved_excluded_txf_dates=['2023-11-13'],
                  production_scoring_authorized=True,source_panel_sha256=self.panel_hash,
                  frozen_protocol_sha256=self.protocol_hash,forecast_version='warmstart_v2',
                  warmstart_protocol_sha256=self.v2_hash,evidence_sha256=hashes,
                  implementation_sha256=implementation_hashes(self.root),
                  **{key:False for key in AUTHORIZATION_LIMITS})
        auth.update(changes)
        self.write(AUTH,auth)

    def test_missing_evidence_blocks(self):
        (self.root/EVIDENCE['validation'][0]).unlink()
        self.assertEqual(self.evaluate()['status'],'BLOCKED')
        self.assertFalse(self.evaluate()['checks'][2]['passed'])

    def test_actual_v2_data_passes_but_no_authorization(self):
        gate=self.evaluate()
        self.assertEqual([c['passed'] for c in gate['checks']],[True,True,True,False,True])
        self.assertEqual(gate['status'],'BLOCKED')
        self.assertEqual(gate['blockers'],['模型版本與證據授權'])
        proof=gate['checks'][-1]
        p=self.read(PRED_FILE)
        self.assertEqual(proof['score'],p['score'])
        self.assertEqual(proof['forecast_sha256'],sha((self.root/PRED_FILE).read_bytes()))
        self.assertEqual(proof['inputs_sha256'],p['inputs_sha256'])
        self.assertEqual(proof['official_response_evidence_count'],24)
        self.assertEqual(proof['validated_history_input_count'],49)
        self.assertEqual(proof['evidence'],PRED_FILE)
        self.assertFalse(proof['independent_validation_passed'])
        self.assertFalse((self.root/AUTH).exists())

    def test_all_verified_evidence_allows_exact_v2_score(self):
        self.certify_fixture()
        gate,audit=evaluate_gate_with_audit(self.root,self.panel_hash,self.protocol_hash,now=taipei(NOW))
        self.assertEqual(gate['status'],'PASS')
        self.assertTrue(gate['production_scoring_authorized'])
        self.assertEqual(gate['authorization_scope'],AUTHORIZATION_SCOPE)
        self.assertFalse(gate['independent_validation_passed'])
        self.assertFalse(gate['live_trading_authorized'])
        self.assertEqual(gate['authorization_sha256'],sha((self.root/AUTH).read_bytes()))
        rows=[v2_score_row(record,audit.distributions) for record in audit.records]
        self.assertEqual(official_v2_score(gate,rows),rows[0])
        for changes in ({'date':'2026-12-17'},{'status':'prospective_research'},
                        {'status':'historical_warmstart_research'},{'score':99},{'inputs_sha256':'a'*64}):
            with self.assertRaises(ValueError):
                official_v2_score(gate,[dict(rows[0],**changes)])

    def test_prior_version_authorization_cannot_promote_v2(self):
        for changes in ({'forecast_version':'legacy_v1'}, {'warmstart_protocol_sha256':'a'*64},
                        {'forecast_version':None}, {'warmstart_protocol_sha256':None}, {'evidence_sha256':None}):
            self.certify_fixture(**changes)
            gate=self.evaluate()
            self.assertEqual(gate['status'],'BLOCKED')
            self.assertFalse(gate['checks'][3]['passed'])
            self.assertTrue(gate['checks'][4]['passed'])

    def test_unscoped_or_overbroad_authorization_is_rejected(self):
        for changes in ({'schema_version':1},{'authorization_scope':'unrestricted'},
                        {'validation_basis':'independent_prospective'},
                        {'approved_excluded_txf_dates':[]},{'authorization_id':''},
                        {'implementation_sha256':{}},
                        *({key:True} for key in AUTHORIZATION_LIMITS),
                        *({key:None} for key in AUTHORIZATION_LIMITS)):
            with self.subTest(changes=changes):
                self.certify_fixture(**changes)
                gate=self.evaluate()
                self.assertEqual(gate['status'],'BLOCKED')
                self.assertFalse(gate['production_scoring_authorized'])
                self.assertFalse(gate['checks'][3]['passed'])
                self.assertTrue(gate['checks'][4]['passed'])

    def test_authorization_not_backdated_or_future_dated(self):
        self.certify_fixture()
        self.assertFalse(self.evaluate('2026-12-20T13:58:59')['checks'][3]['passed'])
        self.assertTrue(self.evaluate('2026-12-20T13:59:00')['checks'][3]['passed'])
        for invalid in ('2026-12-20T13:59:00','2026-12-20T13:59:00+08:00',
                        'invalid',None,'2026-12-21T00:00:00+00:00'):
            with self.subTest(invalid=invalid):
                self.certify_fixture(authorized_at_utc=invalid)
                self.assertFalse(self.evaluate()['checks'][3]['passed'])

    def test_changed_core_implementation_invalidates_authorization(self):
        self.certify_fixture()
        p=self.root/'scripts/dashboard_scores.py'
        p.write_bytes(p.read_bytes()+b'\n# version change\n')
        gate=self.evaluate()
        self.assertEqual(gate['status'],'BLOCKED')
        self.assertFalse(gate['checks'][3]['passed'])
        self.assertTrue(gate['checks'][4]['passed'])

    def test_valid_authorization_does_not_override_expired_forecast(self):
        self.certify_fixture()
        gate=self.evaluate('2026-12-21T14:15:00')
        self.assertTrue(gate['production_scoring_authorized'])
        self.assertEqual(gate['status'],'BLOCKED')
        self.assertFalse(gate['checks'][4]['passed'])
        self.assertIsNone(official_v2_score(gate,[]))

    def test_changed_replay_input_blocks_numeric_certification(self):
        self.certify_fixture()
        report=self.read(REPLAY)
        report['input_sha256'][VINTAGES]='different'
        self.write(REPLAY,report)
        self.assertFalse(self.evaluate()['checks'][0]['passed'])

    def test_historical_metrics_must_exceed_base_rate(self):
        self.certify_fixture()
        path=EVIDENCE['validation'][0]
        report=self.read(path)
        report['horizons']['20d']['metrics']['alert_event_n']=0
        self.write(path,report)
        self.assertFalse(self.evaluate()['checks'][2]['passed'])

    def test_changed_evidence_requires_new_authorization(self):
        self.certify_fixture()
        p=self.root/EVIDENCE['calendar'][0]
        p.write_bytes(p.read_bytes()+b' ')
        self.assertEqual(self.evaluate()['status'],'BLOCKED')
        self.assertFalse(self.evaluate()['checks'][3]['passed'])

    def test_weekend_and_next_session_freshness(self):
        for when in ('2026-12-18T22:00','2026-12-19T18:00',NOW,
                     '2026-12-21T08:29:59','2026-12-21T08:30','2026-12-21T14:14:59'):
            with self.subTest(when=when):
                p=self.check(when)
                self.assertTrue(p['passed'])
                self.assertEqual((p['forecast_session'],p['next_session']),(DAY,TARGET))
                self.assertEqual(p['valid_until_taipei'],'2026-12-21T14:15:00+08:00')

    def test_after_close_and_missed_deadline_no_stale_fallback(self):
        for when,reason in (('2026-12-21T14:15','awaiting_issuance_window'),
                            ('2026-12-21T20:01','missing_current_v2_forecast'),
                            ('2026-12-22T08:30','missed_issuance_deadline')):
            with self.subTest(when=when):
                c=self.check(when)
                self.assertFalse(c['passed'])
                self.assertEqual(c['forecast_session'],TARGET)
                self.assertEqual(c['reason_code'],reason)
                self.assertNotIn('score',c)

    def test_holiday_and_calendar_coverage(self):
        # Real published 12/25 holiday; Fri holiday + weekend skip to Mon.
        for when in ('2026-12-25T08:00','2026-12-26T20:00','2026-12-27T22:00'):
            a,n,deadline,expiry=forecast_window(taipei(when),warm.calendar())
            self.assertEqual((a,n),('2026-12-24','2026-12-28'))
            self.assertEqual(deadline.isoformat(),'2026-12-28T08:30:00+08:00')
            self.assertEqual(expiry.isoformat(),'2026-12-28T14:15:00+08:00')
        self.assertFalse(self.check('2028-01-03T20:00')['passed'])

    def test_missing_v2_never_promotes_legacy_or_reconstruction(self):
        self.certify_fixture()
        (self.root/PRED_FILE).unlink()
        self.write('storage/prospective/forecasts/2026-12-20.json',
                   {'status':'prospective_research','date':'2026-12-20','score':50})
        self.write(STATUS,dict(self.status,predictions=0,latest_prediction_session=None,
                    latest_prediction_created_at_utc=None,
                    research_reconstruction={'date':DAY,'score':85,'not_a_prospective_prediction':True}))
        self.assertEqual(self.evaluate()['status'],'BLOCKED')
        self.assertEqual(self.check()['reason_code'],'missing_current_v2_forecast')

    def test_tampered_forecast_fields_withheld(self):
        original=self.read(PRED_FILE)
        for changes in ({'score':99},{'inputs_sha256':'a'*64},{'score':True},
                        {'protocol_sha256':'a'*64},{'github_run_id':'local'},
                        {'next_session':'2026-12-22'},{'created_at_utc':'2026-12-21T00:30:00+00:00'},
                        {'warmup_sessions':22}):
            with self.subTest(changes=changes):
                self.write(PRED_FILE,dict(original,**changes))
                self.assertEqual(self.check()['reason_code'],'v2_audit_failed')
                self.assertFalse(self.check()['passed'])

    def test_future_source_with_recomputed_hash_withheld(self):
        p=self.read(PRED_FILE)
        p['inputs'][DAY]['price']['known_at_utc']='2026-12-19T00:00:00+00:00'
        p['inputs_sha256']=sha(canonical(p['inputs']))
        self.write(PRED_FILE,p)
        self.assertFalse(self.check()['passed'])

    def test_retained_source_hash_or_file_mismatch_withheld(self):
        path=f'{SOURCE_EVIDENCE}/price/{DAY}.json'
        evidence=self.read(path)
        self.write(path,dict(evidence,response_sha256='a'*64))
        self.assertFalse(self.check()['passed'])
        self.assertIn('retained_response_evidence_mismatch',self.check()['detail'])
        (self.root/path).unlink()
        self.assertFalse(self.check()['passed'])

    def test_status_mismatch_or_audit_failure_withheld(self):
        for changes in ({'predictions':0},{'latest_prediction_session':'2026-12-17'},
                        {'status':'audit_failed'},{'protocol_sha256':'a'*64},
                        {'checked_at_utc':'2026-12-21T00:00:00+00:00'}):
            with self.subTest(changes=changes):
                self.write(STATUS,dict(self.status,**changes))
                self.assertFalse(self.check()['passed'])

    def test_future_forecast_cannot_qualify(self):
        self.write(STATUS,dict(self.status,checked_at_utc='2026-12-18T12:00:00+00:00'))
        self.assertFalse(self.check('2026-12-18T20:05')['passed'])

    def test_research_calibration_matches_dashboard(self):
        panel=json.loads(PANEL.read_text())
        frozen=verify_frozen()
        rows=reconstruct(panel['rows'],frozen_distributions(),2)
        report=calibration_report(panel,'test',frozen,rows)
        self.assertEqual(report['historical_sessions'],718)
        self.assertEqual(report['valid_historical_scores'],696)
        self.assertEqual(report['latest_research'],rows[-1])
        self.assertTrue(all(v['transformed_observations']>600 for v in report['signals'].values()))


if __name__=='__main__':
    unittest.main()
