import unittest, datetime as dt
from unittest.mock import patch
import gemini_pilot_20261229 as P
import gemini_submit as G
def now(h,m,day=29): return dt.datetime(2026,12,day,h,m,tzinfo=G.TW)
def event(ed):
    return {'ref':P.BRANCH,'head_commit':{'added':[f'docs/management/gemini-pilot-trigger/20261229-v{ed}.txt'],'modified':[],'removed':[]}}
class PilotTest(unittest.TestCase):
    def test_v1_and_v2(self):
        self.assertEqual(P.select_edition(event(1),now(8,5))[0],1)
        self.assertEqual(P.select_edition(event(2),now(9,16))[0],2)
    def test_window(self):
        for ed,h,m in ((1,7,59),(1,8,30),(2,9,14),(2,9,30)):
            with self.assertRaises(G.Refuse): P.select_edition(event(ed),now(h,m))
    def test_wrong_day(self):
        with self.assertRaises(G.Refuse): P.select_edition(event(1),now(8,5,28))
    def test_mutation(self):
        e=event(1); e['head_commit']['modified']=['.github/scripts/gemini_submit.py']
        with self.assertRaises(G.Refuse): P.select_edition(e,now(8,5))
    def test_wrong_branch(self):
        e=event(1); e['ref']='refs/heads/main'
        with self.assertRaises(G.Refuse): P.select_edition(e,now(8,5))
    def test_micro_only(self):
        rows=[{'Contract':'TX','ContractMonth(Week)':'202701','Date':'20261228','TradingSession':'一般交易時段','Last':'40000'},
              {'Contract':'TMF','ContractMonth(Week)':'202701','Date':'20261228','TradingSession':'一般交易時段','Last':'37980'}]
        with patch.object(G,'http_json',return_value=(200,rows)):
            text,_=P.daily_micro(P.DATE,dt.date(2026,12,28))
        self.assertTrue(P.verified_daily); self.assertIn('37980',text); self.assertNotIn('40000',text)
    def test_stale(self):
        rows=[{'Contract':'TMF','ContractMonth(Week)':'202701','Date':'20261224','TradingSession':'一般','Last':'37980'}]
        with patch.object(G,'http_json',return_value=(200,rows)):
            text,_=P.daily_micro(P.DATE,dt.date(2026,12,28))
        self.assertFalse(P.verified_daily); self.assertIn('待確認',text)
if __name__=='__main__': unittest.main(verbosity=2)
