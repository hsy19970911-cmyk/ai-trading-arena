# -*- coding: utf-8 -*-
"""第四輪的回歸測試（GPT 第三輪審核的 8 項）＋第一階段檢查檔。離線執行。"""
import importlib.util, inspect, io, json, os, ssl, sys, unittest
from datetime import date, datetime, timedelta
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_arena as T, test_round3 as R
from test_arena import DAY, Cal, Q, Stocks, ab, at, quiet, raw, st, tap, ts
import stage1, stage2_prep


class N1Authorization(R.DayH):
    MARKS = ('bars_1m', 'snapshot_id', '"last"')

    def go(self, r, sent, hm='09:21'):
        r.ask = lambda ai, c, p: (sent.append(p), c['_guard'](), ab.test_plan('gemini', 2, DAY))[2]
        r.next_try.clear(); r.tick()

    def text(self, r, ai='gpt'):
        with open(r.dir(DAY, f'{ai}_v2_prompt.md'), encoding='utf-8') as f: return f.read()

    def test_old_cached_prompt_not_reused(self):
        r, gh, log = self.runner(Cal(), '09:21', True); p, has = r.prompt('gemini', 2, DAY, ''); self.assertTrue(has); self.assertIn('bars_1m', p)
        r.prompt('gpt', 2, DAY, '')
        self.cfg['allow_ai_market_data'] = False; sent = []; self.go(r, sent)                 # 重開或中途關掉分享
        self.assertEqual(len(sent), 1)
        for x in sent + [self.text(r), self.text(r, 'gemini')]:
            for m in self.MARKS: self.assertNotIn(m, x)

    def test_prompt_from_older_version_not_trusted(self):
        """上一版程式留下、沒有標記的提示詞檔，也不能拿來用。"""
        r, gh, log = self.runner(Cal(), '09:21', True); os.makedirs(r.dir(DAY), exist_ok=True)
        with open(r.dir(DAY, 'gemini_v2_prompt.md'), 'w', encoding='utf-8') as f: f.write('"last": 987654 bars_1m')
        self.cfg['allow_ai_market_data'] = False; sent = []; self.go(r, sent); self.assertNotIn('987654', sent[0])

    def test_revoked_between_build_and_send(self):
        r, gh, log = self.runner(Cal(), '09:21', True); flags = iter([True] + [False] * 9); r.share = lambda: next(flags); sent = []; self.go(r, sent)
        self.assertEqual(len(sent), 1); self.assertNotIn('bars_1m', sent[0])

    def test_every_attempt_rechecks(self):
        n, ok = [], [True]
        def guard():
            if not ok[0]: raise ab.ArenaError('授權已關閉')
        def fetch(url, h, body, timeout=0, before=None):
            for _ in range(3): before(); n.append(1); ok[0] = False                          # 第一次送出後、重試前關掉
        with mock.patch.dict(os.environ, GEMINI_API_KEY='k' * 9), self.assertRaisesRegex(ab.ArenaError, '關閉'):
            ab.ask_ai('gemini', dict(self.cfg, _guard=guard), 'x', fetch)
        self.assertEqual(len(n), 1)

    def test_flag_reread_from_file(self):
        p = os.path.join(self.tmp, 'c.json'); ab.save_json(p, {'allow_ai_market_data': True}); self.cfg['_path'] = p
        r, *_ = self.runner(Cal(), '09:21', True); self.assertTrue(r.share())
        ab.save_json(p, {'allow_ai_market_data': False}); self.assertFalse(r.share()); os.remove(p); self.assertFalse(r.share())


class N2Trial(T.TapBase):
    def start(self, code='TM01'):
        self.t = ts('13:55'); ab.save_json(tap._path('trial.json'), {'code': code}); tap._config(); tap.merge(['TX00'], dict(sent=[], bad=''))

    def res(self): tap.drain(); tap._trial(); return tap._load('trials.json', {}).get('TM01')

    def test_old_quote_ignored(self):
        self.t = ts('10:00'); self.tick(0, 5); tap.drain(); self.start(); self.assertIsNone(self.res())      # 早上留下的報價
        self.tick(1, 9, sim=1); self.assertIsNone(self.res())                                                # 試撮也不算
        self.tick(1, 9); r = self.res(); self.assertEqual((r['result'], r['quote']['volume']), ('captured', 9)); self.assertGreaterEqual(r['quote']['quoted_at'], r['started_at'])

    def test_old_quote_times_out(self):
        self.t = ts('10:00'); self.tick(0, 5); tap.drain(); self.start(); self.t += tap.TRIAL_SEC + 1; r = self.res(); self.assertEqual((r['result'], r['quote']), ('no_quote', {}))

    def test_trading_day_must_match(self):
        for d, ok in ((20261225, False), (20261229, False), (20261228, True), (0, True)):
            tap._reset(); self.start(); self.t += 1; q = Q('TM01', 'n', 100, 5); q.nTradingDay = d; tap.on_quote(q, 1)
            self.assertEqual(bool(self.res()), ok, d); os.path.exists(tap._path('trials.json')) and os.remove(tap._path('trials.json'))

    def test_rejected_beats_old_quote(self):
        self.t = ts('10:00'); self.tick(0, 5); tap.drain(); self.start(); tap._s['trial_done'] = 'rejected'; self.assertEqual(self.res()['result'], 'rejected')

    def test_same_code_can_be_tried_again(self):
        self.start(); self.tick(1, 5); self.assertEqual(self.res()['quote']['volume'], 5)
        ab.save_json(tap._path('trial.json'), {'code': 'TM01'}); tap._config(); self.t += 60; tap.merge(['TX00'], dict(sent=[], bad='')); self.tick(1, 8); self.assertEqual(self.res()['quote']['volume'], 8)

    def test_verify_side_rechecks(self):
        cfg = dict(self.cfg); q = dict(name='微台01', open=38002.0, high=38201.0, low=37899.0, last=38101.0)
        for start, got in ((ts('13:55'), ts('13:54')), (ts('13:55'), None), (None, ts('13:55')), (ts('13:55'), ts('13:55', date(2026, 12, 25)))):
            ab.save_json(tap._path('trials.json'), {'TM01': dict(at=ts('13:55'), started_at=start, result='captured', quote=dict(q, quoted_at=got))})
            with self.assertRaisesRegex(ab.ArenaError, '重新試訂'): ab.verify_code(cfg, 'TM01', lambda *a, **k: T.Verify.REC, lambda: at('20:00'))


class N3Close(R.ForH):
    PLAN = T.Formal.PLAN
    S = property(lambda s: raw(src=ts('13:30'), cover=list(range(int(ts('09:00')), int(ts('13:30')), 60))) | {'id': '2303'})
    fut, D = R.A7.fut, R.A7.D

    def test_stock(self):
        c = lambda **k: st.completeness(self.S | k, DAY, None, ('現股當沖', '2303'))[0]
        self.assertIsNone(c()); old = ts('13:30', date(2026, 12, 25))
        self.assertIn('日盤', c(source_ts=old, closed=True)); self.assertIn('日盤', c(feed_ts=old, closed=True)); self.assertIn('日盤', c(source_ts=ts('08:59'), closed=True))
        self.assertIn('日盤', c(source_ts=None, closed=True)); self.assertIn('報價日期', c(date='2026-12-25')); self.assertIsNone(c(date='2026-12-28'))
        self.assertIn('不是這個商品', c(id='2408')); self.assertIn('不同', c(last=101.0))

    def test_future(self):
        d = {('CCF', '202701'): {'一般': dict(self.D)}}; c = lambda daily=d, **k: st.completeness(self.fut(underlying='2303') | k, DAY, daily, ('個股期', '2303'))[0]
        self.assertIsNone(c())
        self.assertIn('不是這個商品', c(underlying='2408')); self.assertIn('不是這個商品', c(kind='micro_future', product='TMF'))
        for t in (ts('15:00'), ts('13:45', date(2026, 12, 25)), ts('03:00')): self.assertIn('日盤', c(source_ts=t)); self.assertIn('日盤', c(feed_ts=t))
        self.assertIn('日期', c({('CCF', '202701'): {'一般': dict(self.D, date='20261225')}}))

    def test_official_rows_carry_their_date(self):
        r = ab.daily_rows(T.Verify.REC, DAY); self.assertTrue(r); self.assertEqual({s['date'] for v in r.values() for s in v.values()}, {'20261228'})


class N4N5Plans(R.ForH):
    PLAN = T.Formal.PLAN
    FULL = R.Carry.FULL

    def test_invalid_plan_is_not_zero_trades(self):
        P = ab.test_plan('gpt', 1, DAY)
        for bad in ('', '亂寫', P.replace('2026-12-28', '2026-12-24'), P.replace('AI: GPT', 'AI: Muse'), P.replace('現股當沖: 無', ''), P.replace('個股期: 無', '個股期: 看情況')):
            orders, manual = st.orders_from((at('08:10'), bad), None, 'gpt'); self.assertEqual(orders, []); self.assertEqual(manual[0]['section'], '整份作業', bad)
            if bad:
                r = self.run_(self.FULL, bad); self.assertFalse(r['ready'], bad); self.assertIsNone(r['result']['gpt']['accounts'])
        self.assertEqual(st.orders_from((at('08:10'), P), None, 'gpt'), ([], []))                              # 真的寫「無」才是零交易

    def test_version_slot_checked(self):
        one, two = ab.test_plan('gpt', 1, DAY), ab.test_plan('gpt', 2, DAY)
        self.assertTrue(st.orders_from((at('08:10'), two), None)[1]); self.assertTrue(st.orders_from(None, (at('09:25'), one))[1])
        self.assertTrue(st.orders_from((at('08:10'), one.replace('AI: GPT', 'AI: 路人')), None)[1])

    CASES = {'第一版': 1, '第1版': 1, '第二版': 2, '第2版': 2, '第 2 版': 2, '第２版': 2, '2': 2, 'v2': 2, '二版': 2, '第二版（09:25 更新）': 2, '第二版（修正第一版）': 2,
             '第一版 2026-12-28': 1, '第一版 / 第二版': None, '1/2': None, '第三版': None, '第12版': None, '2026': None, '': None, '最終版': None}

    def test_n5_one_rule_everywhere(self):
        spec = importlib.util.spec_from_file_location('sc', os.path.join(R.REPO, '.github', 'scripts', 'submission_check.py')); sc = importlib.util.module_from_spec(spec); spec.loader.exec_module(sc)
        for v, want in self.CASES.items():
            t = ab.test_plan('gpt', 2, DAY).replace('版本: 第二版', f'版本: {v}')
            self.assertEqual((ab.version_of(t), sc.version_of(t)), (want, want), v)
            self.assertEqual(any('版本' in x for x in ab.validate_plan(t, 'gpt', 2, DAY)), want != 2, v)
            a, b = st.pick_versions([(at('09:25'), t)]); self.assertEqual((bool(a), bool(b)), (want == 1, want == 2), v)
            if want is None: self.assertIn('看不懂', st.late([(at('09:25'), t)], a, b)[0])

    def test_unused_late_first_version_is_reported(self):
        p = ab.test_plan('gpt', 1, DAY); h = [(at('08:10'), p), (at('09:20'), p + '#x')]; self.assertIn('沒有採用', st.late(h, *st.pick_versions(h))[0])


class N6N7Sim(R.SetH):
    OPT, BAL = T.Settle.OPT, T.Settle.BAL
    S = dict(進場條件='09:15 後 5 分 K 收在 99.5 以上', 條件='09:15 後 5 分 K 收在 99.5 以上', 停損='98')

    def test_n6_margin_must_be_real_number(self):
        nan, inf = float('nan'), float('inf')
        for sec, mk, good, bads in (('台指期規則', lambda v: dict(TMF=v), 35000, (None, 0, -1, nan, inf, -inf, True, '35000', [1])),
                                    ('個股期', lambda v: dict(stock_future_rates={'2303': v}), .162, (None, 0, -.1, nan, inf, True, '0.162', 16.2))):
            run = lambda m: st.simulate([o := self.order(sec, **self.S)], {(sec, o['code']): self.bars({}, '08:45')}, dict(self.OPT, margin=m), self.BAL)
            self.assertTrue(run(mk(good))['trades'], sec)
            for v in bads:
                r = run(mk(v)); self.assertFalse(r['trades'], (sec, v)); self.assertIn('保證金未知', r['review'][0])
            for m in (None, [], 'x'): self.assertFalse(run(m)['trades'])
        r = st.simulate([o := self.order('個股期', **self.S)], {('個股期', '2303'): self.bars({}, '08:45')}, dict(self.OPT, margin=dict(stock_future_rates=nan)), self.BAL); self.assertFalse(r['trades'])

    def two(self, cut):
        a = dict(self.order('現股當沖', **self.S), end=cut); b = dict(self.order('現股當沖', **self.S), ver=2, start=cut)
        return st.simulate([a, b], {('現股當沖', '2303'): self.bars({19: (99,) * 4, **{i: (99,) * 4 for i in range(15, 24)}, 24: (100,) * 4})}, self.OPT, self.BAL)

    def test_n7_same_second_is_manual(self):
        """第一版的訊號在 09:25:00；第二版的 commit 在前一秒、同一秒、後一秒。"""
        s = 1 / 60
        r = self.two(565); self.assertIn('同一秒', r['review'][0]); self.assertNotIn(1, [t['version'] for t in r['trades']])
        r = self.two(565 + s); self.assertEqual(([t['version'] for t in r['trades']], r['review']), ([1], []))        # 訊號先：照第一版
        r = self.two(565 - s); self.assertEqual(([t['version'] for t in r['trades']], r['review']), ([2], []))        # 第二版先：第一版不能再觸發

    def test_n7_same_second_without_signal_is_fine(self):
        a = dict(self.order('現股當沖', **dict(self.S, 進場條件='09:15 後 5 分 K 收在 120 以上', T1='130', T2='140', 停損='110')), end=565); self.assertEqual(self.run1([a], {})['review'], [])


class N8Clock(T.Base):
    f = staticmethod(lambda r: ab.finish(r, at('10:00'), Cal().is_trading_day))

    def test_any_future_time_is_never_fresh(self):
        ok = raw(src=ts('10:00') - 2); self.assertEqual((self.f(ok)['status'], self.f(ok)['clock_lead_seconds']), ('fresh', 0))
        for k in ('source_ts', 'feed_ts', 'received_ts'):
            for d, want in ((.01, 'clock_skew'), (1, 'clock_skew'), (5, 'clock_skew'), (5.01, 'stale'), (600, 'stale')):
                r = self.f(ok | {k: ts('10:00') + d}); self.assertEqual((r['status'], r['usable'], r['clock_lead_seconds']), (want, False, d), (k, d))
        r = self.f(ok | {'m1': ok['m1'] + [[int(ts('10:00')) + 3, 1, 1, 1, 1, 1]]}); self.assertEqual((r['status'], r['usable']), ('clock_skew', False))
        self.assertEqual(self.f(ok | {k: ts('10:00') for k in ('source_ts', 'feed_ts', 'received_ts')})['status'], 'fresh')

    def market(self, lead, moves):
        self.now = at('10:00'); slept = []
        def sleep(s): slept.append(s); self.now += timedelta(seconds=s if moves else 0)
        w = T.types.SimpleNamespace(tx=lambda: raw('index_future', src=ts('10:00') + lead) | {'id': 'TX'}, overseas=lambda: [])
        s = ab.Market(self.cfg, Cal(), quiet, watch=w, fugle=Stocks(lambda: ts('10:00') - 1), clock=lambda: self.now, sleep=sleep).build(); return s, slept

    def test_limits_recorded_in_snapshot(self):
        s, slept = self.market(-1, True); self.assertEqual((s['time_limits'], slept), (dict(future_tolerance_seconds=5, waited_seconds=0, stale_seconds=ab.STALE, silent_seconds=ab.SILENT_MAX), []))
        s, slept = self.market(1.5, True); self.assertEqual((s['time_limits']['waited_seconds'], s['quotes'][0]['status'], s['quotes'][0]['clock_lead_seconds']), (1.5, 'fresh', 0))   # 等時間追上才算即時
        s, slept = self.market(1.5, False); self.assertEqual((s['quotes'][0]['status'], s['quotes'][0]['usable']), ('clock_skew', False))
        s, slept = self.market(30, True); self.assertEqual((slept, s['quotes'][0]['status']), ([], 'stale'))


class HolidayTls(T.Base):
    """證交所憑證：先嚴格，只有確認缺 SKI 才用相容模式。"""
    def go(self, reason, url=ab.holiday_url(2026)):
        logs, got = [], []
        def strict(u, *a, **k):
            if reason: raise ab.CertError('www.twse.com.tw', reason)
            return 'strict'
        with mock.patch.object(ab, 'http_json', strict), mock.patch.object(ab, '_compat_get', lambda u: got.append(u) or 'compat'):
            try: r = ab.holiday_json(url, lambda lv, ev, **k: logs.append((ev, k['reason'])))
            except ab.CertError as e: r = e.reason
        return r, got, logs

    def test_strict_first_and_only_missing_ski_falls_back(self):
        self.assertEqual(self.go(None), ('strict', [], []))
        self.assertEqual(self.go(ab.NO_SKI), ('compat', [ab.holiday_url(2026)], [('tls_compat', ab.NO_SKI)]))
        for why in ('certificate has expired', 'unable to get local issuer certificate', 'Missing Authority Key Identifier', 'self-signed certificate', "Hostname mismatch, certificate is not valid for 'www.twse.com.tw'."):
            self.assertEqual(self.go(why), (why, [], []))
        u = 'https://www.twse.com.tw/other'; self.assertEqual(self.go(ab.NO_SKI, u), (ab.NO_SKI, [], []))

    def test_compat_mode_is_narrow(self):
        c = ab.compat_context(); self.assertEqual((c.verify_mode, c.check_hostname, c.verify_flags & ssl.VERIFY_X509_STRICT), (ssl.CERT_REQUIRED, True, 0))
        self.assertTrue(ab.holiday_url(2026).startswith('https://www.twse.com.tw/'))
        with mock.patch.object(ab.urllib.request, 'build_opener', side_effect=AssertionError('不該連線')):
            for u in ('http://www.twse.com.tw/rwd/zh/holidaySchedule/holidaySchedule?response=json', 'https://www.twse.com.tw/', 'https://api.github.com/', ab.holiday_url(2026) + '&x=1'):
                with self.assertRaisesRegex(ab.ArenaError, '只限'): ab._compat_get(u)
        seen = []
        def build(*h):
            self.assertTrue(any(isinstance(x, ab._NoRedirect) for x in h))
            return T.types.SimpleNamespace(open=lambda req, timeout: (seen.append((req.get_method(), dict(req.headers))), io.BytesIO(b'{}'))[1])
        with mock.patch.object(ab.urllib.request, 'build_opener', build), mock.patch.dict(os.environ, FUGLE_API_KEY='k' * 20): self.assertEqual(ab._compat_get(ab.holiday_url(2026)), {})
        self.assertEqual(seen[0][0], 'GET'); self.assertNotIn('k' * 20, str(seen)); self.assertEqual(set(seen[0][1]), {'Accept', 'User-agent'})

    def test_cert_error_not_retried_and_never_relaxed_elsewhere(self):
        n = []
        def op(req, timeout=0): n.append(1); e = ssl.SSLCertVerificationError(1, 'x'); e.verify_message = ab.NO_SKI; raise ab.urllib.error.URLError(e)
        with mock.patch.object(ab, '_opener', T.types.SimpleNamespace(open=op)), mock.patch.object(ab, '_compat_get', side_effect=AssertionError('不該放寬')):
            for u in ('https://api.github.com/x', ab.Fugle.BASE):
                with self.assertRaises(ab.CertError): ab.http_json(u)
        self.assertEqual(len(n), 2)

    def test_calendar_records_compat(self):
        logs = []; J = {'data': [['2026-12-25', '行憲紀念日']]}
        with mock.patch.object(ab, 'http_json', side_effect=ab.CertError('www.twse.com.tw', ab.NO_SKI)), mock.patch.object(ab, '_compat_get', lambda u: J):
            c = ab.Calendar(os.path.join(self.tmp, 'h.json'), log=lambda lv, ev, **k: logs.append(ev), clock=lambda: at('10:00')); self.assertIs(c.is_trading_day(DAY), True); self.assertIs(c.is_trading_day(date(2026, 12, 25)), False)
        self.assertEqual(logs, ['tls_compat'])


class Stage1Verdict(T.Base):
    def market(self, step=35, src=None, day=True, hm='10:00'):
        self.now = at(hm); cal = Cal(); cal.is_trading_day = lambda d: day
        s = src or (lambda: self.now.timestamp() - 1); w = T.types.SimpleNamespace(tx=lambda: raw('index_future', src=s()) | {'id': 'TX'}, overseas=lambda: [])
        def sleep(x): self.now += timedelta(seconds=step)
        return ab.Market(self.cfg, cal, quiet, watch=w, fugle=Stocks(s), clock=lambda: self.now, sleep=quiet), sleep

    def rows(self, stocks=('2303',), **k):
        m, sleep = self.market(**k); return stage1.quotes(m, stocks=stocks, sleep=sleep)

    def test_live_needs_moving_time(self):
        self.assertEqual(stage1.verdict(self.rows()), (0, '全部通過'))
        t = ts('10:00') - 1; r = self.rows(src=lambda: t); self.assertEqual(stage1.verdict(r)[0], 2); self.assertIn('沒有前進', str(r))       # 資料停住
        t2 = ts('10:00') - 400; self.assertEqual(stage1.verdict(self.rows(src=lambda: t2))[0], 1)

    def test_not_live_is_never_all_pass(self):
        for k in (dict(hm='14:30', src=lambda: ts('13:29')), dict(day=False, src=lambda: ts('13:29', date(2026, 12, 24)))):
            c, text = stage1.verdict(self.rows(**k)); self.assertEqual(c, 2, text); self.assertIn('不算全部通過', text)

    def test_unknown_calendar_fails_and_closed_not_counted(self):
        r = self.rows(day=None, src=lambda: ts('10:00') - 1); self.assertEqual(stage1.verdict(r)[0], 1); self.assertFalse([x for ok, x in r if ok is True])

    def test_no_fugle_key_is_not_pass(self):
        r = self.rows(stocks=None); self.assertEqual(stage1.verdict(r)[0], 2); self.assertTrue(all(ok is None for ok, x in r if x.startswith('2303')))

    def test_readable_rules(self):
        q = dict(status='closed', last=1, bars_1m=[1], minutes=dict(missing=0, outage=0), kind='stock', first_bar='2026-12-24T09:00:00+08:00'); f = stage1.readable
        self.assertTrue(f(q, False)); self.assertIsNone(f(q, None))
        for k in (dict(last=None), dict(bars_1m=[]), dict(minutes=dict(missing=1, outage=0)), dict(first_bar='2026-12-24T09:01:00+08:00'), dict(status='missing')): self.assertFalse(f(q | k, False), k)

    def test_missing_quote_fails(self):
        self.assertFalse(stage1.live_rows([{'quotes': []}], [('stock', '2303')])[0][0])

    def test_too_few_tests_is_not_pass(self):
        with mock.patch.object(unittest.TestLoader, 'discover', lambda *a, **k: unittest.TestSuite()): self.assertEqual(stage1.verdict(stage1.offline())[0], 1)


class Stage2Prep(T.Base):
    SRC = ("import time\np1 = skQ = _rc = None\n" + T.SKELETON).replace('\n', '\r\n')

    def go(self, src=None, name='watch_tx.py', extra=None, sim=False):
        d = os.path.join(self.tmp, 'app'); os.makedirs(d, exist_ok=True); p = os.path.join(d, name)
        with open(p, 'w', encoding='utf-8', newline='') as f: f.write(self.SRC if src is None else src)
        extra and open(os.path.join(d, extra), 'w').close(); sim = sim and stage2_prep.sha(p)[:12]; before = (sorted(os.listdir(d)), stage2_prep.sha(p), os.stat(p).st_mtime_ns)
        rows = stage2_prep.rehearse(p, os.path.join(self.tmp, 'bak'), sim or ''); self.assertEqual((sorted(os.listdir(d)), stage2_prep.sha(p), os.stat(p).st_mtime_ns), before); return rows

    def test_original_untouched_and_backup_exact(self):
        r = self.go(); self.assertFalse([x for ok, x in r if ok is False], r)
        b = os.path.join(self.tmp, 'bak'); self.assertEqual(stage2_prep.sha(os.path.join(b, os.listdir(b)[0], 'watch_tx.py')), stage2_prep.sha(os.path.join(self.tmp, 'app', 'watch_tx.py')))

    def test_incompatible_versions_stop(self):
        T_ = '# [arena_' + 'tap]'
        for src, why in ((self.SRC.replace('health.install()', ''), '不相容'), (self.SRC + T_, '已經有掛勾'), (self.SRC.replace('def quote(s, d)', 'def quote(s, x)'), '找不到 d')): self.assertIn(why, str([x for ok, x in self.go(src) if ok is False]))
        self.assertIn('不是 watch_tx.py', self.go(name='other.py')[0][1]); self.assertIn('要先確認來源', str(self.go(extra='arena_tap.py')))

    def test_broken_hook_detected(self):
        with mock.patch.object(tap, 'merge', lambda want, p1: ['TM01'] + want): self.assertTrue([x for ok, x in self.go(self.sync(), sim=True) if ok is False])

    def sync(self): return self.SRC.replace('list(BASE)', 'list(CODES) + list(lg)').replace('def page1_sync():\r\n', "def page1_sync():\r\n    if time.time() - p1['t'] < 10: return\r\n    p1['t'] = time.time()\r\n")

    def test_simulation_runs_and_cannot_touch_files(self):
        r = self.go(self.sync(), sim=True); self.assertEqual([x[:2] for ok, x in r if ok is not True], ['和審'], r)
        r = self.go(self.sync().replace("    key = ','.join(want)", "    open('x')\r\n    key = ','.join(want)"), sim=True); self.assertIn('open', str([x for ok, x in r if ok is None]))


class Stage1(T.Base):
    def test_isolated_and_no_prices(self):
        src = inspect.getsource(stage1)
        for w in ('watch_tx', 'apply_tap_patch', 'ARENA_LIVE', "'--apply'"): self.assertNotIn(w, src)
        gh = T.FakeGitHub(lambda: at('08:10')); gh.repo['full_name'] = 'o/r'
        real = gh.__call__
        def api(m, rel, body=None, timeout=20): return real(m, rel, body, timeout)
        sub = ab.Submitter(self.cfg, quiet, clock=lambda: at('08:10'), api=api, sleep=quiet); out = stage1.github(self.cfg, sub)
        self.assertTrue(all(ok for ok, _ in out), out); self.assertEqual(len(gh.puts), 8); self.assertTrue(all(p.startswith('test/arena-bridge/') for p in gh.puts))

    def test_ctrl_v_paste_works(self):
        """真實 Windows 發生過：按 Ctrl+V 只收到 \\x16，兩把鑰匙都變成無效內容送出去。"""
        tok = 'github_pat_' + 'A' * 82
        def read(keys, clip=tok + '\r\n'):
            it = iter(keys); return stage1.read_hidden('', lambda: next(it), lambda: clip)
        with mock.patch('builtins.print'):
            self.assertEqual(read('\x16\r'), tok); self.assertEqual(read(tok + '\r'), tok)                 # Ctrl+V、滑鼠右鍵
            self.assertEqual(read('\x16\r', ''), ''); self.assertEqual(read('\xe0Rab\bc\r'), 'ac')

    def test_wrong_secret_is_never_used(self):
        tok, key = 'github_pat_' + 'A' * 82, 'k' * 40
        with mock.patch.dict(os.environ), mock.patch('builtins.print') as out:
            for n in ('ARENA_GITHUB_TOKEN', 'FUGLE_API_KEY'): os.environ.pop(n, None)
            for name, seq, want in (('ARENA_GITHUB_TOKEN', ['x', key, tok], tok), ('FUGLE_API_KEY', [tok, '短', key], key), ('X', [''], None)):
                it = iter(seq); self.assertEqual(stage1.ask(name, '', lambda p: next(it)), want is not None); self.assertEqual(os.environ.get(name), want)
            self.assertNotIn(tok, str(out.mock_calls)); self.assertNotIn(key, str(out.mock_calls))

    def test_holiday_failure_reason_shown(self):
        cal = Cal(); cal.is_trading_day = lambda d: None
        w = T.types.SimpleNamespace(tx=lambda: raw('index_future', src=ts('10:00') - 1) | {'id': 'TX'}, overseas=lambda: [])
        out = str(stage1.quotes(ab.Market(self.cfg, cal, quiet, watch=w, fugle=Stocks(lambda: ts('10:00') - 1), clock=lambda: at('10:00')), ['憑證錯誤'])); self.assertIn('原因=憑證錯誤', out); self.assertIn('不能判定', out)

    def test_future_minutes_not_counted_missing(self):
        r = ab.finish(raw('index_future', src=ts('10:00') - 1, m1=[[int(ts('09:58')), 1, 1, 1, 1, 1], [int(ts('09:59')), 1, 1, 1, 1, 1]]) | {'since': ts('09:58'), 'cover': None}, at('10:00'), lambda d: None)
        self.assertEqual((r['status'], r['minutes']['missing']), ('closed', 0))

    def test_quotes_report_has_no_price(self):
        w = T.types.SimpleNamespace(tx=lambda: raw('index_future', src=ts('10:00') - 1, last=38123.0) | {'id': 'TX'}, overseas=lambda: [])
        mk = ab.Market(self.cfg, Cal(), quiet, watch=w, fugle=Stocks(lambda: ts('10:00') - 1), clock=lambda: at('10:00')); out = stage1.quotes(mk, sleep=quiet)
        self.assertNotIn('38123', json.dumps(out, ensure_ascii=False)); self.assertTrue(any('TX' in x for _, x in out))


if __name__ == '__main__':
    unittest.main()
