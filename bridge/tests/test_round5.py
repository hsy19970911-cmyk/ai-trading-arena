# -*- coding: utf-8 -*-
"""第五輪審核（GPT）的回歸測試。離線執行。"""
import importlib.util, io, os, shutil, ssl, sys, unittest
from datetime import date, datetime
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_arena as T, test_round3 as R, test_round4 as F
from test_arena import DAY, Cal, ab, at, quiet, raw, st, tap, ts
import stage1, stage2_prep


class A1Own(R.DayH):
    V1 = T.Formal.PLAN.replace('昨收資料: 隔離測試', '昨收資料: 台積電 1085.5 聯電 47.35').replace('09:15 後 5 分 K 收在 99.5 以上', '09:15 後站上 47.35，現價 47.80').replace('理由: [x]', '理由: [外資買超 12345 張]')

    def test_unauthorized_second_prompt_has_only_safe_fields(self):
        r, gh, log = self.runner(Cal(), '09:21', True); self.cfg['allow_ai_market_data'] = False; os.makedirs(r.dir(DAY), exist_ok=True)
        with open(r.dir(DAY, 'gemini_v1.md'), 'w', encoding='utf-8') as f: f.write(self.V1)
        sent = []; r.ask = lambda ai, c, p: (sent.append(p), ab.test_plan('gemini', 2, DAY))[1]; r.tick(); self.assertEqual(len(sent), 1)
        for w in ('1085.5', '47.35', '47.80', '12345', '聯電', '外資', '停損: 98', 'T1: 105', 'T2: 110'): self.assertNotIn(w, sent[0])
        for w in ('代號: 2303', '方向: 多'): self.assertIn(w, sent[0])

    def test_authorized_prompt_keeps_full_plan(self):
        self.assertIn('外資買超', ab.make_prompt('gemini', 2, DAY, '', {'x': 1}, self.V1)); self.assertNotIn('外資買超', ab.make_prompt('gemini', 2, DAY, '', None, self.V1))

    def test_no_prices_and_plan_kept_locally(self):
        """第六輪審核：停損、T1、T2 也不送；完整的第一版留在本機。"""
        o = ab.safe_own(T.Formal.PLAN.replace('方向: 多', '方向: 多，昨收 47.35')); self.assertEqual(o, '台指期規則: 無\n個股期: 無\n現股當沖: \n  - 代號: 2303，方向: 多')
        self.assertEqual(ab.safe_own('隨便貼 47.35 的行情'), '台指期規則: 無\n個股期: 無\n現股當沖: 無')
        r, gh, log = self.runner(Cal(), '09:21', True); self.cfg['allow_ai_market_data'] = False; os.makedirs(r.dir(DAY), exist_ok=True); p = r.dir(DAY, 'gemini_v1.md')
        with open(p, 'w', encoding='utf-8') as f: f.write(self.V1)
        r.ask = lambda *a: ab.test_plan('gemini', 2, DAY); r.tick()
        with open(p, encoding='utf-8') as f: self.assertEqual(f.read(), self.V1)


class A2Close(R.ForH):
    PLAN = T.Formal.PLAN
    COV = property(lambda s: list(range(int(ts('09:00')), int(ts('13:30')), 60)))

    def test_needs_closing_bar(self):
        full = raw(src=ts('13:30'), cover=self.COV) | {'id': '2303', 'closed': True}; c = lambda m1, **k: st.completeness(full | {'m1': m1} | k, DAY, None, ('現股當沖', '2303'))
        self.assertEqual(c(full['m1']), (None, 100.0)); body = full['m1'][:-1]; self.assertEqual(full['m1'][-1][0], ts('13:30'))
        for m1 in (body, full['m1'][:-6], body + [[int(ts('13:30')), 100, 100, 100, 100, 0]]): self.assertIn('K 線', c(m1)[0]); self.assertIsNone(c(m1)[1])
        self.assertIn('不同', c(body + [[int(ts('13:30')), 101, 101, 101, 101, 5]])[0])

    def test_only_the_1330_bar(self):
        """第六輪審核：14:30 的盤後 K 線不能當成收盤價。"""
        full = raw(src=ts('14:31'), cover=self.COV, m1=raw(src=ts('13:30'))['m1']) | {'id': '2303', 'closed': True}; body = full['m1'][:-1]; b = lambda hm, v=5: [int(ts(hm)), 100, 100, 100, 100, v]
        c = lambda m1: st.completeness(full | {'m1': m1}, DAY, None, ('現股當沖', '2303')); self.assertEqual(c(body + [b('13:30')]), (None, 100.0))
        for m1 in (body + [b('14:30')], body + [b('13:30'), b('14:30')], body + [b('13:31')], body + [b('13:30'), b('13:33', 0)], body + [b('13:29')]): self.assertTrue(c(m1)[0]); self.assertIsNone(c(m1)[1])

    def test_close_bar_must_be_confirmed(self):
        full = raw(src=ts('13:30'), cover=self.COV) | {'closed': True}; self.assertTrue(self.run_(full)['ready'])
        for v in (None, '', True, '13:25', '14:30'):
            self.cfg['settle']['close_bar'] = v; shutil.rmtree(self.cfg['data_dir']); r = self.run_(full); self.assertFalse(r['ready'], v); self.assertIn('close_bar', str(r['result']['gpt']['not_ready']))
        self.assertIsNone(ab.load_json(os.path.join(os.path.dirname(stage1.__file__), 'config.example.json'), {})['settle']['close_bar'])

    def test_missing_closing_bar_blocks_settlement(self):
        full = raw(src=ts('13:30'), cover=self.COV) | {'closed': True}; r = self.run_(full | {'m1': full['m1'][:-1]}); self.assertFalse(r['ready']); self.assertIsNone(r['result']['gpt']['accounts'])


class A3Plan(T.Base):
    P = ab.test_plan('gpt', 1, DAY)
    bad = lambda s, a, b: ab.validate_plan(s.P.replace(a, b), 'gpt', 1, DAY)

    def test_zero_trade_marker(self):
        for sec in ab.SECTIONS:
            for ok in ('無', '無 ', '無。', '無（原聯電多單自第二版起取消；09:20 前已核對未觸發）', '無 # 今天不做'): self.assertEqual(self.bad(sec + ': 無', f'{sec}: {ok}'), [], ok)
            for no in ('無法判斷', '無資料', '無，但 2303 看多', '無法確認', '無/待確認', '無（待確認）', '無（無法判斷）', '無意見', '', '沒有'): self.assertTrue(self.bad(sec + ': 無', f'{sec}: {no}'), (sec, no))
        self.assertIn('又列了單', str(ab.validate_plan(T.Formal.PLAN.replace('現股當沖:', '現股當沖: 無'), 'gpt', 1, DAY)))

    def test_not_zero_trades_in_settlement(self):
        o, m = st.orders_from((at('08:10'), self.P.replace('現股當沖: 無', '現股當沖: 無法判斷')), None, 'gpt'); self.assertEqual((o, m[0]['section']), ([], '整份作業'))

    def test_name_exact(self):
        for ok in ('GPT', 'gpt', 'GPT（秘書）', 'GPT (x)'): self.assertEqual(self.bad('AI: GPT', 'AI: ' + ok), [], ok)
        for no in ('NotGPT', 'GPT2', 'ChatGPT', 'ChatGPT GPT-6', 'GPT Claude', 'GPT/Muse', 'GPT（Claude 代寫）', '', 'GPT-4'): self.assertTrue(self.bad('AI: GPT', 'AI: ' + no), no)
        self.assertIsNone(ab.ai_of('AI: 我不是 GPT')); self.assertEqual([ab.ai_of(ab.test_plan(a, 1, DAY)) for a in ab.AIS], list(ab.AIS))


class A4Version(unittest.TestCase):
    CASES = {**{v: None for v in ('第一版及第二版', '第二版與第一版', '第一版 第二版', '第二版 第一版', '第一版和第二版', '第一版、2', '第二版/1', 'v1 v2', '第一版-第二版', '第一版～第二版', '第一版（更新第二版）', '第二版（第一版）',
             '第一版、第二版', '第一版+第二版', '第二版（第三版）', '第一版第二版', '1&2', '第二版（沿用第三版）', '第二版（修正第三版）', '第二版（取代第四版）', '第三版（修正第一版）', '第二版（修正第一版及第三版）')},
             **{v: 2 for v in ('第二版', '第2版', '第二版（修正第一版）', '第二版（第一版作廢）', '第二版 修正第一版停損', '第二版（取代第一版）', '第二版（第1次修正）', '第二版（09:25 更新）', '第二版，1 檔取消', '第二版（2303 停損改 98）', '第二版 2026-12-2')},
             **{v: 1 for v in ('第一版', '第1版', '第一版 2026/12/1', '第一版（08:10）')}}

    def test_same_rule_in_both_places(self):
        spec = importlib.util.spec_from_file_location('sc5', os.path.join(R.REPO, '.github', 'scripts', 'submission_check.py')); sc = importlib.util.module_from_spec(spec); spec.loader.exec_module(sc)
        for v, want in self.CASES.items(): self.assertEqual((ab.version_of('版本: ' + v), sc.version_of('版本: ' + v)), (want, want), v)


class B1Live(F.Stage1Verdict):
    def seq(self, *secs, status='fresh'):
        q = lambda s: dict(kind='stock', id='2303', status=status, usable=status == 'fresh', age_seconds=1, source_time=None if s is None else f'2026-12-28T10:00:{s:02}+08:00')
        return stage1.live_rows([{'quotes': [q(s)]} for s in secs], [('stock', '2303')])[0][0]

    def test_every_step_checked(self):
        self.assertIs(self.seq(1, 30, 59), True); self.assertIs(self.seq(1, 1, 59), True)
        self.assertIs(self.seq(10, 5, 59), False); self.assertIs(self.seq(10, 59, 30), False)          # 中間或最後倒退
        self.assertIsNone(self.seq(9, 9, 9)); self.assertIs(self.seq(1, None, 59), False); self.assertIs(self.seq(1, 30, 59, status='missing'), False)


class C6Close(unittest.TestCase):
    J = [{'Date': '1151228', 'Code': '2303', 'ClosingPrice': '100.00'}]

    def go(self, last='13:30', j=None, compat=False, **k):
        r = raw(src=ts('13:30'), cover=[]) | {'m1': [[int(ts('09:00')), 1, 1, 1, 1, 1], [int(ts(last)), 100, 100, 100, 100, 5]]} | k
        def fetch(u, log):
            self.assertEqual(u, ab.DAILY_CLOSE_URL)
            if j == 'err': raise ab.ArenaError('斷線')
            if compat: log('warn', 'tls_compat', reason=ab.NO_SKI)
            return self.J if j is None else j
        rows = stage1.close_rows({'2303': r}, ['2303'], fetch); self.assertNotIn('100', str(rows)); return rows

    def test_rules(self):
        r = self.go(); self.assertIs(r[1][0], True); self.assertIn('13:30', r[1][1]); self.assertIn('1/1', r[2][1]); self.assertIn('1151228', r[0][1]); self.assertIn('嚴格憑證驗證', r[0][1])
        self.assertIn('相容模式', self.go(compat=True)[0][1])
        for k in (dict(last='14:30'), dict(last='13:25'), dict(j=[dict(self.J[0], ClosingPrice='99')])): r = self.go(**k); self.assertIs(r[1][0], False); self.assertIn('0/1', r[2][1])
        for j in ([], [dict(self.J[0], Date='1151225')], [dict(self.J[0], ClosingPrice='--')], [dict(self.J[0], Code='2330')], [{'Code': '2303'}]): r = self.go(j=j); self.assertIsNone(r[1][0]); self.assertIn('0/1', r[2][1])
        r = self.go(j='err'); self.assertIsNone(r[1][0]); self.assertIn('查不到', r[1][1]); self.assertIn('斷線', r[0][1])
        self.assertEqual(self.go(source_ts=ts('10:00'))[0][0], stage1.INFO)

    def test_compat_allows_only_this_api(self):
        u = ab.DAILY_CLOSE_URL; self.assertTrue(ab.compat_allowed(u))
        for x in (u + '?x=1', u + '/', u.replace('https', 'http'), u.replace('STOCK_DAY_ALL', 'STOCK_DAY_AVG_ALL'), 'https://openapi.twse.com.tw/', ab.TAIFEX_DAILY, ab.Fugle.BASE, 'https://api.github.com/'):
            self.assertFalse(ab.compat_allowed(x), x)
            with mock.patch.object(ab, 'http_json', side_effect=ab.CertError('h', ab.NO_SKI)), mock.patch.object(ab.urllib.request, 'build_opener', side_effect=AssertionError('不該連線')), self.assertRaises(ab.CertError): ab.twse_json(x)


class B2Holiday(unittest.TestCase):
    J = {'data': [['2026-12-25', '行憲紀念日']]}

    def test_weekend_still_queries_and_says_so(self):
        n = []; sat = datetime(2026, 12, 26, 10, tzinfo=ab.TW)
        def q(u, log): n.append(u); return self.J
        rows, j = stage1.holiday(sat, [], q); self.assertEqual((n, rows[0][0]), ([ab.holiday_url(2026)], True)); self.assertIn('嚴格憑證驗證', rows[1][1]); self.assertIn('週末，沒有用到證交所', rows[2][1])
        self.assertIn('extra_closed，沒有用到', stage1.holiday(at('10:00'), [str(DAY)], q)[0][-1][1]); self.assertIn('證交所休市日清單', stage1.holiday(at('10:00'), [], q)[0][-1][1])

    def test_weekend_failure_is_not_hidden(self):
        def q(u, log): raise ab.ArenaError('斷線')
        rows, j = stage1.holiday(datetime(2026, 12, 26, 10, tzinfo=ab.TW), [], q); self.assertIs(rows[0][0], False); self.assertIn('斷線', rows[0][1]); self.assertIsNone(j); self.assertEqual(stage1.verdict(rows)[0], 1)

    def test_asks_for_this_year(self):
        """真實 Windows 發生過：12/25 不指定年度，證交所給的是 2027 年的表（26 個休市日）。"""
        got = []; tmp = T.tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        def site(url): got.append(url); return self.J if url.endswith('&date=20260101') else {'data': [['2027-01-01', '元旦']]}
        c = ab.Calendar(os.path.join(tmp.name, 'h.json'), fetch=site, clock=lambda: datetime(2026, 12, 25, 3, tzinfo=ab.TW)); self.assertIs(c.is_trading_day(date(2026, 12, 25)), False); self.assertIs(c.is_trading_day(date(2026, 12, 24)), True)
        rows, _ = stage1.holiday(datetime(2026, 12, 25, 3, tzinfo=ab.TW), [], lambda u, log: site(u)); self.assertIs(rows[0][0], True); self.assertTrue(all(u == ab.holiday_url(2026) for u in got))

    def test_url_rule_only_varies_by_year(self):
        u = ab.holiday_url(2026); self.assertTrue(ab.is_holiday_url(u) and ab.is_holiday_url(ab.holiday_url(2027)))
        for x in (u + '&x=1', u.replace('https', 'http'), u.replace('0101', '0102'), u.replace('www.twse.com.tw', 'www.twse.com.tw.evil.example'), u[:-8] + '２０２６0101', u + '\n', ab.HOLIDAY_BASE): self.assertFalse(ab.is_holiday_url(x), x)

    def test_compat_and_wrong_year_reported(self):
        def q(u, log): log('warn', 'tls_compat', reason=ab.NO_SKI); return self.J
        self.assertIn('相容模式', stage1.holiday(at('10:00'), [], q)[0][1][1]); self.assertIs(stage1.holiday(datetime(2027, 1, 4, 10, tzinfo=ab.TW), [], q)[0][0][0], False)


class B3Gate(unittest.TestCase):
    def go(self, py, off):
        wrote = []; keep = {}
        with mock.patch.object(stage1, 'python_ok', lambda: [(py, 'py')]), mock.patch.object(stage1, 'offline', lambda: [(off, 'off')]), mock.patch.object(stage1, 'github', lambda cfg: wrote.append(1) or [(True, 'gh')]), \
             mock.patch.object(stage1, 'holiday', lambda *a: ([(True, 'h')], None)), mock.patch.object(stage1, 'quotes', lambda *a: [(True, 'q')]), mock.patch.object(stage1, 'ask', lambda *a: True), \
             mock.patch.object(stage1, 'REPORT', os.path.join(self.tmp, 'r.txt')), mock.patch('builtins.print'), mock.patch.object(sys, 'stdout', io.TextIOWrapper(io.BytesIO())), mock.patch.object(sys, 'stderr', io.TextIOWrapper(io.BytesIO())):
            code = stage1.main()
        return bool(wrote), code

    def setUp(self):
        t = T.tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup); self.tmp = t.name

    def test_no_write_after_failed_checks(self):
        self.assertEqual(self.go(True, True), (True, 0)); self.assertEqual(self.go(False, True), (False, 1)); self.assertEqual(self.go(True, False), (False, 1))


class B456(F.Stage2Prep):
    def test_fingerprint_covers_stage2(self):
        real = open; seen = []
        def spy(f, *a, **k): seen.append(os.path.basename(str(f))); return real(f, *a, **k)
        with mock.patch('builtins.open', spy): stage1.fingerprint()
        self.assertIn('stage2_prep.py', seen); self.assertIn('stage1.py', seen)

    def test_default_never_executes(self):
        with mock.patch.object(stage2_prep, 'simulate', side_effect=AssertionError('不該執行')): r = self.go(self.sync())
        self.assertIn('純靜態', str(r)); self.assertTrue([x for ok, x in r if ok is None and '人工檢查' in x])

    def test_simulate_needs_matching_fingerprint(self):
        d = os.path.join(self.tmp, 'watch_tx.py')
        with open(d, 'w', encoding='utf-8', newline='') as f: f.write(self.sync())
        with mock.patch.object(stage2_prep, 'simulate', side_effect=AssertionError('不該執行')):
            for s in ('沒有給指紋', '0' * 12, stage2_prep.sha(d)[:4]): self.assertTrue([x for ok, x in stage2_prep.rehearse(d, os.path.join(self.tmp, 'b'), s) if ok is False and '指紋' in x], s)

    def test_reviewed_shape_is_plain_text(self):
        """各版 Python 都要算出同一個值，所以寫死一個已知答案，不只比前後相同。"""
        a = "def f(x=1, *, y='字'):\n    return x, y\n"; self.assertEqual(stage2_prep.shape(a), '25973fa9e16c')
        self.assertEqual(stage2_prep.shape(a), stage2_prep.shape(a.replace('\n', '  \r\n'))); self.assertNotEqual(stage2_prep.shape(a), stage2_prep.shape(a.replace('x, y', 'y, x')))

    def test_strict_flag_is_explicit(self):
        def old(*a, **k): c = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT); c.verify_flags &= ~ssl.VERIFY_X509_STRICT; return c       # 模擬預設不嚴格的 Python
        with mock.patch.object(ssl, 'create_default_context', old): c, d = ab.strict_context(), ab.compat_context()
        self.assertTrue(c.verify_flags & ssl.VERIFY_X509_STRICT); self.assertFalse(d.verify_flags & ssl.VERIFY_X509_STRICT); self.assertEqual({x.verify_mode for x in (c, d)}, {ssl.CERT_REQUIRED}); self.assertTrue(c.check_hostname and d.check_hostname)


for base in (F.Stage1Verdict, F.Stage2Prep):                      # 只借輔助函式，不重跑第四輪的測試
    for sub in (B1Live, B456):
        if issubclass(sub, base):
            for n in dir(base):
                if n.startswith('test_') and n not in vars(sub): setattr(sub, n, None)
del base, sub, n                                                  # 留著的話，同一組測試會被重複載入

if __name__ == '__main__':
    unittest.main()
