"""Independent stdlib-only regression tests: no API/network, no repo writes."""
import unittest, hashlib, os, contextlib, io
from datetime import datetime, date
from unittest.mock import patch
import gemini_submit as G

D = date(2026,12,29)
P = 'test/gemini-autosubmit/fixed-id/2026-12-29/gemini.md'
def tm(h,m,s=0,day=29):
    return datetime(2026,12,day,h,m,s,tzinfo=G.TW)
def plan(edition=1, body=''):
    return ('修改紀錄:\n全部保留\n' if edition==2 else '') + f'版本: 第{"一" if edition==1 else "二"}版\n日期: {D}\nAI: Gemini\n大盤看法: 盤整\n信心: 1\n昨收資料: 待確認\n參考昨天: 無\n台指期規則:\n{body}個股期:\n現股當沖:\n'
def sha(s): return hashlib.sha1(s.encode()).hexdigest()
class FakeGH:
    def __init__(self,files=None,when='2026-12-29T00:10:00Z',tamper=False):
        self.files=dict(files or {}); self.puts=[]; self.reads=[]; self.when=when; self.tamper=tamper
    def get(self,path):
        self.reads.append(path); v=self.files.get(path); return v, sha(v) if v is not None else None
    def put(self,path,body,msg,expected=None):
        before=self.get(path)[1]
        if expected!=before: raise G.Refuse('CAS conflict')
        self.puts.append((path,expected)); self.files[path]=body+('tamper' if self.tamper else '')
        return '1'*40,sha(body),self.when

class Safety(unittest.TestCase):
    def assert_no_write(self,gh,fn):
        with self.assertRaises(G.Refuse): fn()
        self.assertEqual(gh.puts,[])
    def test_01_cross_deadline(self):
        gh=FakeGH(); self.assert_no_write(gh,lambda:G.submit(gh,P,plan(),1,tm(8,20),production=True,clock=lambda:tm(8,30)))
    def test_02_guard(self):
        gh=FakeGH(); self.assert_no_write(gh,lambda:G.submit(gh,P,plan(),1,tm(8,20),production=True,clock=lambda:tm(8,29,30)))
    def test_03_date_roll(self):
        gh=FakeGH(); self.assert_no_write(gh,lambda:G.submit(gh,P,plan(),1,tm(8,20),production=True,clock=lambda:tm(8,20,day=30)))
    def test_04_first_exists(self):
        gh=FakeGH({P:plan()}); self.assert_no_write(gh,lambda:G.submit(gh,P,plan(),1,tm(8,20)))
    def test_05_second_missing(self):
        gh=FakeGH(); self.assert_no_write(gh,lambda:G.submit(gh,P,plan(2),2,tm(9,20)))
    def test_06_second_duplicate(self):
        gh=FakeGH({P:plan(2)}); self.assert_no_write(gh,lambda:G.submit(gh,P,plan(2),2,tm(9,20),expected_sha=sha(plan(2))))
    def test_07_second_race(self):
        gh=FakeGH({P:plan()+'\nchanged'}); self.assert_no_write(gh,lambda:G.submit(gh,P,plan(2),2,tm(9,20),expected_sha=sha(plan())))
    def test_08_second_same_path(self):
        gh=FakeGH(); a=G.submit(gh,P,plan(),1,tm(8,20)); b=G.submit(gh,P,plan(2),2,tm(9,20),expected_sha=a['blob'])
        self.assertEqual([x[0] for x in gh.puts],[P,P]); self.assertEqual(b['result'],'isolated_verified')
    def test_09_second_no_mutated_trade(self):
        gh=FakeGH({P:plan(body='  - 條件: 09:05 後\n')}); self.assert_no_write(gh,lambda:G.submit(gh,P,plan(2),2,tm(9,20),expected_sha=sha(gh.files[P])))
    def test_10_late_commit_report(self):
        gh=FakeGH(when='2026-12-29T00:30:01Z'); a=G.submit(gh,P,plan(),1,tm(8,20),production=True,clock=lambda:tm(8,20))
        self.assertEqual(a['result'],'written_unverified'); self.assertEqual(len(gh.puts),1); self.assertIn('超出',a['reason'])
    def test_11_readback_mismatch(self):
        gh=FakeGH(tamper=True); a=G.submit(gh,P,plan(),1,tm(8,20)); self.assertEqual(a['result'],'written_unverified'); self.assertTrue(a['commit'])
    def test_12_missing_receipt_time(self):
        gh=FakeGH(when=None); a=G.submit(gh,P,plan(),1,tm(8,20)); self.assertEqual(a['result'],'written_unverified')
    def test_13_main_default_no_network(self):
        with patch.dict(os.environ,{},clear=True), patch.object(G,'http_json',side_effect=AssertionError('must not call network')):
            with self.assertRaises(SystemExit): G.main(['--edition','1','--test-id','x'])
            with self.assertRaises(SystemExit): G.main(['--edition','1','--mode','production'])
    def test_14_dot_path_rejected(self):
        with patch.dict(os.environ,{},clear=True):
            with self.assertRaises(SystemExit): G.main(['--edition','1','--test-id','../real'])
    def test_15_429_refused(self):
        with patch.object(G,'http_json',side_effect=G.HTTPError('u',429,'quota',{},None)):
            with self.assertRaises(G.Refuse): G.Gemini(key='TEST').ask('x')
    def test_16_stale_quote(self):
        with patch.object(G,'fugle',return_value={'symbol':'1101','previousClose':50,'date':'2026-12-28'}):
            self.assertIsNone(G.stock_info('1101',D,1))
    def test_17_date_and_version_unique(self):
        self.assertFalse(G.plan_identity(plan()+'\n日期: 2026-12-29',D,1))
    def test_18_successful_production_time(self):
        gh=FakeGH(when='2026-12-29T00:20:01Z'); a=G.submit(gh,P,plan(),1,tm(8,20),production=True,clock=lambda:tm(8,20)); self.assertEqual(a['result'],'submitted')
    def test_19_early_second(self):
        gh=FakeGH({P:plan()}); self.assert_no_write(gh,lambda:G.submit(gh,P,plan(2),2,tm(9,14),expected_sha=sha(plan())))
    def test_20_missing_trade_section(self):
        with self.assertRaises(G.Refuse): G.trade_sections_text(plan().replace('現股當沖:\n',''))
    def test_21_clock_must_be_live(self):
        gh=FakeGH(); self.assert_no_write(gh,lambda:G.submit(gh,P,plan(),1,tm(8,20),production=True))
    def test_22_full_main_pair_frozen_file(self):
        gh=FakeGH()
        def build(a,now,gem,gh_,read):
            if a.edition==2: self.assertEqual(read(a.path),plan())
            return plan(a.edition), {}
        with patch.dict(os.environ,{'GEMINI_ISOLATED_LIVE_ENABLED':'true','GH_TOKEN':'FAKE','REPOSITORY':'hsy19970911-cmyk/ai-trading-arena'},clear=True), patch.object(G,'GitHub',return_value=gh), patch.object(G,'build',side_effect=build), patch.object(G,'http_json',side_effect=AssertionError('network')), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(G.main(['--edition','1','--test-id','fixed-id','--now','2026-12-29T08:10']),0)
            self.assertEqual(G.main(['--edition','2','--test-id','fixed-id','--now','2026-12-29T09:20']),0)
        self.assertEqual([x[0] for x in gh.puts],[P,P])
    def test_23_holiday(self):
        self.assertFalse(G.is_trading_day(date(2026,12,25)))
    def test_26_utf8_github_rule_path_ascii(self):
        seen=[]
        def fake(url,*args,**kwargs):
            from urllib.request import Request
            seen.append(Request(url).selector.encode('ascii').decode())
            return 200, {'content':'b2s=', 'sha':'abc'}
        with patch.object(G,'http_json',side_effect=fake):
            self.assertEqual(G.GitHub('fake','fake',branch='branch/name').get('題目.md'),('ok','abc'))
            self.assertEqual(G.GitHub('fake','fake').get('2026-12-24/成績與檢討.md'),('ok','abc'))
        self.assertIn('%E9%A1%8C%E7%9B%AE.md?ref=branch%2Fname',seen[0])
        self.assertIn('/2026-12-24/',seen[1])
        self.assertNotIn('成績',seen[1])

    def test_25_transport_uncertainty_refused(self):
        with patch.object(G,'http_json',side_effect=G.URLError('offline')):
            with self.assertRaisesRegex(G.Refuse,'結果未知'):
                G.GitHub('fake','fake').put(P,plan(),'fake')
    def test_24_incomplete_or_reordered_sections(self):
        with self.assertRaises(G.Refuse): G.trade_sections_text(plan().replace('個股期:\n現股當沖:','現股當沖:\n個股期:'))
if __name__=='__main__': unittest.main(verbosity=2)
