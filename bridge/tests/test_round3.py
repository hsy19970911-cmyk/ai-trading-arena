# -*- coding: utf-8 -*-
"""第三輪審核的回歸測試（A1–A9、B5、B6、C）。離線執行，不連網、不需要金鑰。"""
import glob, inspect, json, os, pathlib, re, shutil, subprocess, sys, tempfile, threading, time, types, unittest
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_arena as T
from test_arena import DAY, Cal, Q, Stocks, ab, at, entry, quiet, raw, st, tap, ts

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def helper(cls):
    """只借用輔助方法，不繼承原本的 test_*（免得同一個測試跑兩次）。"""
    return type(cls.__name__ + 'Helper', (T.Base,), {k: v for k, v in vars(cls).items() if not k.startswith(('test_', '__'))})


SubH, VerH, ForH, SetH, DayH = map(helper, (T.Submit, T.Verify, T.Formal, T.Settle, T.Day))


class A1A2(SubH):
    def test_a1_no_custom_window(self):
        self.assertFalse({'window', 'windows', 'end', 'start'} & set(inspect.signature(ab.Submitter.submit).parameters))
        for v, hm in ((1, '09:25'), (1, '08:31'), (2, '08:10'), (2, '09:31'), (2, '09:20')):
            for s in (self.sub(hm=hm), self.live(hm=hm)):
                with self.assertRaises(ab.ArenaError): self.go(s, v=v)
                self.assertFalse(self.gh.puts)

    def test_a1_run_id_cannot_bypass_live(self):
        s = self.live(hm='12:00')
        with self.assertRaises(ab.ArenaError): s.submit('gpt', 1, ab.test_plan('gpt', 1, DAY), DAY, '123456')
        self.assertFalse(self.gh.puts)

    def test_a2_disabled_after_preflight(self):
        s = self.sub(); real = s.read
        s.read = lambda p: (real(p), ab.save_json(s.stop_file, {}))[0]                      # 檢查都過了、寫入前一刻才按停用
        with self.assertRaisesRegex(ab.ArenaError, '停用'): self.go(s)
        self.assertFalse(self.gh.puts)

    def test_a2_deadline_while_queued(self):
        s = self.sub(hm='08:29'); real = s.read
        s.read = lambda p: (real(p), setattr(self, 'now', at('08:30')))[0]
        with self.assertRaisesRegex(ab.ArenaError, '截止'): self.go(s)
        self.assertFalse(self.gh.puts)

    def test_deadline_to_the_second(self):
        for hm, sec, v, ok in (('08:29', 44, 1, 1), ('08:29', 45, 1, 0), ('08:30', 0, 1, 0), ('09:29', 44, 2, 1), ('09:29', 46, 2, 0), ('09:20', 59, 2, 0)):
            s = self.sub(hm=hm); self.now = at(hm, s=sec)
            try: self.go(s, v=v); got = 1
            except ab.ArenaError: got = 0
            self.assertEqual(got, ok, (hm, sec)); os.path.exists(s.receipts) and os.remove(s.receipts)

    def test_write_conflicts_then_success(self):
        for code in (409, 422, 429, 503):
            s = self.sub(); real, n = self.gh.__call__, []
            def api(m, rel, body=None, timeout=20):
                if m == 'PUT' and not n:
                    n.append(1); raise ab.HttpError(code, 'x')
                return real(m, rel, body, timeout)
            s.api = api; self.assertTrue(self.go(s)['verified'], code); self.assertEqual(len(self.gh.puts), 1); os.remove(s.receipts)

    def test_auth_error_not_retried(self):
        s = self.sub(); n = []; real = self.gh.__call__
        def api(m, rel, body=None, timeout=20):
            if m == 'PUT': n.append(1); raise ab.HttpError(403, 'x')
            return real(m, rel, body, timeout)
        s.api = api
        with self.assertRaises(ab.HttpError): self.go(s)
        self.assertEqual(len(n), 1)

    def test_four_at_once(self):
        s = self.sub(); inside, peak = [], []
        def hook(p): inside.append(p); peak.append(len(inside)); time.sleep(.02); inside.remove(p)
        self.gh.hook = hook
        with T.ThreadPool(4) as pool: r = pool.map(lambda a: self.go(s, ai=a), ab.AIS)
        self.assertTrue(all(x['verified'] for x in r)); self.assertEqual(max(peak), 1)       # 寫入一次一個，不互撞
        self.assertEqual({k.split('/')[1] for k in ab.load_json(s.receipts, {})}, set(ab.AIS))   # 收據沒有互相蓋掉


class A3(T.TapBase):
    env = T.Patch.env

    def test_latest_base_wins(self):
        """原系統剛好新增商品時，旁路代碼失敗：要保住「最新」名單，不能退回舊名單。"""
        ok = {'TX00', '6123', '7777', 'TM01'}
        self.white('TM01'); g = self.env(ok, ['TX00', '6123']); g['page1_sync']()
        g['BASE'].append('7777'); self.white('TM01', 'BAD1'); g['page1_sync']()
        self.assertEqual(self.reqs[-1], (['TX00', '6123', '7777', 'TM01'], True)); self.assertEqual(g['p1']['sent'], ['TX00', '6123', '7777', 'TM01'])

    def test_removed_base_code_not_restored(self):
        self.white('TM01'); g = self.env({'TX00', '6123', 'TM01'}, ['TX00', '6123']); g['page1_sync']()
        g['BASE'].remove('6123'); self.white('TM01', 'BAD1'); g['page1_sync'](); self.assertEqual(g['p1']['sent'], ['TX00', 'TM01'])

    def test_expired_bridge_code_never_costs_base(self):
        self.white('TM01'); g = self.env({'TX00', '6123', '7777', 'TM01'}, ['TX00', '6123']); g['page1_sync'](); g['page1_sync']()
        self.valid -= {'TM01'}; g['BASE'].append('7777')
        for _ in range(40): self.t += 11; g['page1_sync'](); self.assertEqual(g['p1']['sent'][:3], ['TX00', '6123', '7777'])
        self.assertIn('TM01', tap._s['banned'])

    def test_one_bad_code_does_not_sink_the_others(self):
        self.white('BAD1', 'TM01', 'CC01'); g = self.env({'TX00', 'TM01', 'CC01'}, ['TX00'])
        for _ in range(8): self.t += 11; g['page1_sync']()
        self.assertEqual(set(g['p1']['sent']), {'TX00', 'TM01', 'CC01'}); self.assertEqual(set(tap._s['banned']), {'BAD1'})


class A4A5(VerH):
    Q, REC = (38002.0, 38201.0, 37899.0, 38101.0), T.Verify.REC

    def test_a4_old_report_rejected(self):
        self.trial(*self.Q)
        for d in ('20261224', '20261229'):
            with mock.patch.object(self, 'REC', [dict(r, Date=d) for r in T.Verify.REC]), self.assertRaisesRegex(ab.ArenaError, '還沒有'): self.trial(*self.Q)
        with self.assertRaises(ab.ArenaError): ab.match_daily(dict(zip(ab.OHLC, self.Q)), [], DAY)

    def test_a5_needs_official_month_and_date(self):
        ok = ('TM01', '202701', '2027-01-20')
        for args in (('TM01', '202702', '2027-01-20'), ('TM01', '202701', '2027-01-21'), ('TM01', '202701', ''), ('TM01', '202702', '2027-02-17')):
            self.trial(*self.Q)
            with self.assertRaises(ab.ArenaError, msg=args): ab.approve_code(self.cfg, *args, Cal())
            self.assertFalse(ab.Whitelist(self.cfg['feed_dir']).all()[0]['approved'])
        with self.assertRaisesRegex(ab.ArenaError, '查不到'): ab.approve_code(self.cfg, *ok, Cal(None))
        ab.approve_code(self.cfg, *ok, Cal())

    def test_a5_hand_edited_entry_rejected(self):
        for k in (dict(official={}), dict(evidence={}), dict(evidence=dict(date='20261225', product='MXF', month='202701')),
                  dict(official=dict(month='202702', last_trading_day='2027-01-20'))):
            self.assertTrue(ab.Whitelist.problem(entry(**k), Cal()), k)
        self.assertIsNone(ab.Whitelist.problem(entry(), Cal()))

    def test_a5_holiday_shift(self):
        class C(Cal):
            def is_trading_day(s, d): return d != date(2027, 1, 20) and d.weekday() < 5
        self.assertEqual(ab.last_trading_day(2027, 1, C()), date(2027, 1, 21)); self.assertTrue(ab.Whitelist.problem(entry(), C()))

    def test_general_vs_mini(self):
        k = dict(name='聯電期01', kind='stock_future', product='CCF', stock='2303')
        self.assertIsNone(ab.Whitelist.problem(entry('CC01', **k, shares=2000), Cal()))
        for bad in (dict(shares=100), dict(shares=2000, name='小型聯電期01'), {}):
            self.assertTrue(ab.Whitelist.problem(entry('CC01', **{**k, **bad}), Cal()), bad)
        self.assertIsInstance(self.size('一般'), int)
        for s in ('小型', '超大'):
            with self.assertRaises(st.Manual): self.size(s)

    def size(self, spec):
        return st.parse_order('個股期', dict(代號='2303', 規格=spec, 方向='多', 進場條件='09:15 後 5 分 K 收在 101 以上', 停損='99', T1='105', T2='110', 失效條件='10:30 前沒觸發就取消'))['size']


class A6(T.TapBase):
    def test_other_products_prove_nothing(self):
        self.tick(0, 1)
        for i in range(60): self.t += 5; tap.on_quote(Q('TX00', 'n', 100, i), 1)              # 大台一直在跳，微台沒消息
        o = self.out(); self.assertEqual(o['cover'], []); self.assertEqual(o['received_at'], ts('10:00'))

    def test_own_unchanged_volume_proves_no_trade(self):
        self.tick(0, 7); self.tick(300, 7)
        self.assertEqual(len(self.out()['cover']), 4)

    def test_own_jump_after_silence(self):
        self.tick(0, 7); self.tick(60, 7); self.tick(125, 9)                                 # 自己 125 秒沒消息，回來時量變了
        for _ in range(12): self.tick(5)
        m = {int(x - ts('10:00')) // 60 for x in self.out()['cover']}; self.assertFalse({1, 2, 3} & m)

    def test_missed_open(self):
        self.t = ts('08:40'); self.tick(0, 900); self.tick(7 * 60, 50)                       # 08:47 才收到，量已經有 50：開盤沒收到
        for _ in range(13): self.tick(5)
        self.assertNotIn(int(ts('08:45')), self.out()['cover'])

    def test_status_uses_own_feed(self):
        c = dict(quotes={'TM01': dict(code='TM01', name='微台01', last=1.0, open=1.0, high=1.0, low=1.0, volume=5, trade_at=ts('09:50'), received_at=ts('09:50'),
                                      bars=[], cover=[])}, feed_at=ts('10:00'))
        t = ab.CapitalTap(self.cfg['feed_dir']); t.white.save([entry()])
        r = ab.finish(t.future(c, 'micro_future', DAY, None, Cal()), at('10:00'), Cal().is_trading_day)
        self.assertEqual((r['status'], r['usable']), ('outage', False))

    def test_fugle_each_stock_alone(self):
        f = ab.Fugle(); mk = lambda src, **k: raw(src=src, volume_ok=True, m1=[[int(ts('09:00')), 1, 1, 1, 1, 1]], **k)
        a, b = mk(ts('09:05')), mk(ts('10:00')); f.settle_cover([a, b])
        self.assertEqual((len(a['cover']), len(b['cover']), a['feed_ts']), (5, 60, ts('09:05')))


class A7(ForH):
    PLAN = T.Formal.PLAN
    D = dict(open=100.0, high=100.0, low=100.0, last=100.0, volume=300.0, date='20261228')

    def fut(self, **k):
        r = raw('stock_future', src=ts('13:45'), product='CCF', contract_month='202701', cover=list(range(int(ts('08:45')), int(ts('13:45')), 60)))
        return r | dict(self.D, volume=300, date=None) | k

    def test_close_needs_own_official_row(self):
        d = {('CCF', '202701'): {'一般': dict(self.D)}}; c = lambda r, d_: st.completeness(r, DAY, d_)
        self.assertEqual(c(self.fut(), d), (None, 100.0))
        for daily in (None, {}, {('TMF', '202701'): d['CCF', '202701']}, {('CCF', '202702'): d['CCF', '202701']}, {('CCF', '202701'): {'盤後': dict(self.D)}}):
            self.assertEqual(c(self.fut(), daily)[0], st.WAIT_DAILY)
        for k, v in (('last', 101.0), ('high', 102.0), ('volume', 299.0), ('open', None)):
            self.assertIn(k, c(self.fut(), {('CCF', '202701'): {'一般': dict(self.D, **{k: v})}})[0])

    def test_stock_close_is_its_own(self):
        full = raw(src=ts('13:24'), cover=list(range(int(ts('09:00')), int(ts('13:30')), 60)), feed_ts=ts('13:35'))
        self.assertIn('13:30', st.completeness(full, DAY)[0]); self.assertIn('K 線', st.completeness(full | {'closed': True}, DAY)[0])      # 第五輪審核：沒有收盤成交的 K 線就不能確認

    def test_night_session_does_not_replace_day_data(self):
        plan = ab.test_plan('gpt', 1, DAY).replace('個股期: 無', '個股期:\n  - 代號: 2303\n    規格: 一般\n    方向: 多\n    進場條件: 09:15 後 5 分 K 收在 99.5 以上\n    停損: 98\n    T1: 105\n    T2: 110\n    失效條件: 10:30 前沒觸發就取消\n    理由: [x]')
        cfg = dict(self.cfg, ais={'gpt': dict(mode='inbox')}, settle=dict(self.cfg['settle'], margin=dict(day=str(DAY), stock_future_rates={'2303': .162})))
        now = ['13:55']; day_, night = self.fut(underlying='2303'), self.fut(underlying='2303', last=1.0)
        mk = types.SimpleNamespace(stocks=lambda c: [], futures=lambda s: [ab.blank('TMF', 'micro_future', 'x'), night if now[0] > '15:00' else day_],
                                   daily=lambda d: {('CCF', '202701'): {'一般': dict(self.D)}} if now[0] > '15:00' else {})
        r = types.SimpleNamespace(cfg=cfg, market=mk, clock=lambda: at(now[0]), log=quiet, cal=Cal())
        with mock.patch.object(st, 'history', lambda repo, br, p, d, token='': [(at('08:10'), plan)] if '_v1' in p else []):
            a = st.run_day(r, DAY); now[0] = '16:00'; b = st.run_day(r, DAY)
        self.assertEqual((a['ready'], a['waiting'], b['ready']), (False, True, True))


@unittest.skipUnless(shutil.which('git'), '需要 git')
class A8A9(unittest.TestCase):
    """在暫存的 git repo 跑真正的 submission_check.py。"""
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup); self.d = t.name; self.git('init', '-q', '-b', 'main'); os.mkdir(self.p('2026-12-28'))

    def p(self, f): return os.path.join(self.d, f)
    def git(self, *a, **e): subprocess.run(['git', '-C', self.d, *a], check=True, capture_output=True, env=dict(os.environ, **e))

    def put(self, f, hm, v, who='host', day=DAY, sec=0):
        with open(self.p('2026-12-28/' + f), 'w', encoding='utf-8') as h: h.write(ab.test_plan('gpt', v, day) + f'理由: {hm}\n')
        w = at(hm, s=sec).isoformat(); self.git('add', '.')
        self.git('-c', f'user.name={who}', '-c', 'user.email=a@b', 'commit', '-qm', 'x', GIT_COMMITTER_DATE=w, GIT_AUTHOR_DATE=w)

    def row(self):
        r = subprocess.run([sys.executable, '-I', '-X', 'utf8', os.path.join(REPO, '.github/scripts/submission_check.py'), '2026-12-28'], cwd=self.d, capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(r.returncode, 0, r.stderr)
        return [c.strip() for c in next(l for l in r.stdout.splitlines() if l.startswith('| GPT')).split('|')[2:-1]]

    def test_two_files(self):
        self.put('gpt.md', '08:10', 1); self.put('gpt_v2.md', '09:25', 2)
        self.assertEqual(self.row(), ['有', '08:10 準時', '09:25 準時', '09:25 host', '-'])

    def test_a8_only_v2(self):
        with mock.patch.dict(os.environ):
            self.put('gpt_v2.md', '09:25', 2); r = self.row()
        self.assertEqual(r[0], '有'); self.assertEqual(r[2], '09:25 準時'); self.assertNotIn('準時', r[1])

    def test_a8_time_date_version(self):
        for hm, sec, v, day, want in (('09:14', 59, 2, DAY, '早於 09:15'), ('09:30', 1, 2, DAY, '第二版遲交'), ('09:25', 0, 1, DAY, '標成第一版'), ('09:25', 0, 2, date(2026, 12, 24), '第二版檔案日期不是今天')):
            self.setUp(); self.put('gpt.md', '08:10', 1); self.put('gpt_v2.md', hm, v, day=day, sec=sec); self.assertIn(want, self.row()[-1])
        self.setUp(); self.put('gpt.md', '08:10', 1); self.put('gpt_v2.md', '09:15', 2); self.assertEqual(self.row()[-1], '-')

    def test_a9_v2_overwritten(self):
        self.put('gpt.md', '08:10', 1); self.put('gpt_v2.md', '09:20', 2); self.put('gpt_v2.md', '09:25', 2, 'x[bot]'); r = self.row()[-1]
        self.assertIn('被自動流程 x[bot] 覆蓋', r); self.assertIn('建立後又被改 1 次', r)
        self.setUp(); self.put('gpt_v2.md', '09:20', 2); self.put('gpt_v2.md', '09:25', 2, 'other'); self.assertIn('建立後又被改 1 次', self.row()[-1])

    def test_old_single_file_still_works(self):
        self.put('gpt.md', '08:10', 1); self.put('gpt.md', '09:25', 2); self.assertEqual(self.row()[1:3], ['08:10 準時', '09:25 準時'])


class Sim(SetH):
    OPT, BAL = T.Settle.OPT, T.Settle.BAL
    S = dict(進場條件='09:15 後 5 分 K 收在 99.5 以上', 停損='98')

    def test_not_triggered_by_earlier_price(self):
        for start, want in ((565, '09:30'), (9 * 60 + 24, '09:25'), (9 * 60 + 24 + 1 / 60, '09:30')):   # 09:24:00 交可用 09:24 那一分鐘；09:24:01 不行
            o = self.order('現股當沖', **self.S); o['start'] = start
            self.assertEqual(self.run1([o], {})['trades'][0]['entry_time'], want)

    def test_commit_seconds_kept(self):
        a, _ = st.orders_from((at('09:16', s=30), self.plan()), None); self.assertAlmostEqual(a[0]['start'], 556.5)

    def plan(self): return T.Formal.PLAN

    def test_unknown_margin_never_fills(self):
        for sec, m in (('個股期', {}), ('個股期', dict(stock_future_rates={'2408': .1})), ('台指期規則', dict(TMF=0))):
            o = self.order(sec, 條件='09:15 後 5 分 K 收在 99.5 以上', **self.S)
            r = st.simulate([o], {(sec, o['code']): self.bars({}, '08:45')}, dict(self.OPT, margin=m), self.BAL)
            self.assertFalse(r['trades']); self.assertIn('保證金未知', r['review'][0])

    def test_intraminute_risk(self):
        """收盤價沒破、但盤中最低價碰到 -10%：也要停止開新倉。"""
        o = [self.order('現股當沖', **dict(self.S, 停損='80'))]
        r = self.run1(o, {60: (100, 100, 89, 100)}); self.assertTrue(r['accounts']['stock']['halted']); self.assertFalse(r['review'])
        self.assertFalse(self.run1(o, {60: (100, 100, 91, 100)})['accounts']['stock']['halted'])

    def test_risk_not_overstated_or_guessed(self):
        o = [self.order('現股當沖', **self.S)]
        self.assertFalse(self.run1(o, {60: (100, 100, 85, 100)})['accounts']['stock']['halted'])     # 98 就停損了，不會虧到 85
        o = [self.order('現股當沖', **dict(self.S, 停損='80'))]
        self.assertIn('無法確認', self.run1(o, {60: (100, 106, 89, 100)})['review'][0])               # 同一分鐘碰停利也碰門檻：順序不明

    def test_no_substitute_exit_price(self):
        o = self.order('台指期規則', 條件='09:15 後 5 分 K 收在 99.5 以上'); b = [x for x in self.bars({}, '08:45') if st.minute_of(x[0]) != 799]
        r = st.simulate([o], {('台指期規則', 'TMF'): b}, self.OPT, self.BAL)
        self.assertFalse(r['trades']); self.assertIn('平倉價要人工判定', r['review'][0])
        o = self.order('現股當沖', **self.S); k = ('現股當沖', '2303')
        self.assertTrue(st.simulate([o], {k: self.bars({})[:200]}, self.OPT, self.BAL)['review'])
        self.assertTrue(st.simulate([o], {k: self.bars({})}, self.OPT, self.BAL, {k: None})['review'])
        self.assertEqual(st.simulate([o], {k: self.bars({})}, self.OPT, self.BAL, {k: 101.0})['trades'][0]['exit'], 101.0)

    def test_next_open_fill(self):
        opt = dict(self.OPT, fill='next_open'); o = lambda: [self.order('現股當沖', **self.S)]; b = self.bars({20: (99, 99.6, 99, 99.6)})
        k = ('現股當沖', '2303'); self.assertEqual(st.simulate(o(), {k: b}, opt, self.BAL)['trades'][0]['entry'], 99)
        r = st.simulate(o(), {k: [x for x in b if st.minute_of(x[0]) != 560]}, opt, self.BAL)
        self.assertFalse(r['trades']); self.assertIn('進場價', r['review'][0])

    def test_late_versions_flagged(self):
        p = ab.test_plan; one, two = p('gpt', 1, DAY), p('gpt', 2, DAY)
        h = [(at('08:30'), one), (at('09:30', s=1), two)]; a, b = st.pick_versions(h); self.assertEqual((a[0], b), (at('08:30'), None)); self.assertIn('09:30:00', st.late(h, a, b)[0])
        h = [(at('08:30', s=1), one), (at('09:14', s=59), two)]; self.assertEqual(len(st.late(h, *st.pick_versions(h))), 2)
        h = [(at('08:30'), one), (at('09:30'), two)]; self.assertEqual(st.late(h, *st.pick_versions(h)), [])


class Carry(ForH):
    PLAN = T.Formal.PLAN
    FULL = property(lambda s: raw(src=ts('13:30'), cover=list(range(int(ts('09:00')), int(ts('13:30')), 60))))

    def opening(self, **k):
        self.cfg['settle']['opening'] = dict(day=str(DAY), ais={a: dict(stock=100000, future=140000, out=False) | k for a in ab.AIS})

    def test_unconfirmed_rules_or_margin_day(self):
        self.cfg['settle']['rules_confirmed'] = False; r = self.run_(self.FULL); self.assertFalse(r['ready']); self.assertIsNone(r['result']['gpt']['accounts'])

    def test_missing_previous_balance(self):
        self.cfg['settle']['opening'] = {}; r = self.run_(self.FULL); self.assertFalse(r['ready']); self.assertIn('缺少餘額', str(r['result']['gpt']['not_ready']))

    def test_confirm_carries_over_once(self):
        cfg = dict(self.cfg, ais={'gpt': {}}); r = self.run_(self.FULL); self.assertTrue(r['ready'])
        st.confirm(cfg, DAY); end = r['result']['gpt']['accounts']['stock']['end']
        with self.assertRaises(ab.ArenaError): st.confirm(cfg, DAY)
        with self.assertRaisesRegex(ab.ArenaError, '已經確認'): self.run_(self.FULL)
        got, why = st.carry(cfg, Cal(), date(2026, 12, 29)); self.assertIsNone(why); self.assertEqual(got['gpt'], dict(stock=end, future=140000, out=False))
        self.assertTrue(st.carry(cfg, Cal(), date(2026, 12, 30))[1]); self.assertTrue(st.carry(cfg, Cal(None), date(2026, 12, 29))[1])

    def test_confirm_refuses_incomplete(self):
        self.run_(ab.blank('x', 'stock', '沒資料'))
        with self.assertRaises(ab.ArenaError): st.confirm(self.cfg, DAY)

    def test_eliminated_stays_out(self):
        self.opening(future=20000, out=True); r = self.run_(self.FULL)['result']['gpt']
        self.assertEqual((r['trades'], r['out'], r['accounts']['future']['end']), ([], True, 20000))

    def test_v1_only_comparison(self):
        two = ab.test_plan('gpt', 2, DAY)                                                     # 第二版把單刪掉
        cfg = dict(self.cfg, ais={'gpt': {}}); f = Stocks(None); f.stock = lambda c: self.FULL | {'id': c}
        plan = self.PLAN.replace('09:15 後', '09:30 後'); mk = ab.Market(cfg, Cal(), quiet, watch=types.SimpleNamespace(), fugle=f, clock=lambda: at('13:55'))
        with mock.patch.object(st, 'history', lambda repo, br, p, d, token='': [(at('08:10'), plan)] if '_v1' in p else [(at('09:25'), two)]):
            st.run_day(types.SimpleNamespace(cfg=cfg, market=mk, clock=lambda: at('13:55'), log=quiet, cal=Cal()), DAY)
        r = ab.load_json(os.path.join(cfg['data_dir'], str(DAY), 'settle.json'), {})['result']['gpt']
        self.assertEqual((len(r['trades']), len(r['v1_only']['trades'])), (0, 1)); self.assertEqual(r['accounts']['stock']['net'], 0); self.assertLess(r['v1_only']['accounts']['stock']['net'], 0)


class Safety(DayH):
    def test_no_market_data_to_ai_by_default(self):
        with open(os.path.join(REPO, 'bridge', 'config.example.json'), encoding='utf-8') as f: self.assertIs(json.load(f)['allow_ai_market_data'], False)
        for flag in (None, False, 'true', 1):
            self.setUp(); self.cfg.pop('allow_ai_market_data')
            if flag is not None: self.cfg['allow_ai_market_data'] = flag
            r, gh, log = self.runner(Cal(), '09:21', True); sent = []; r.ask = lambda ai, c, p: (sent.append(p), ab.test_plan('gemini', 2, DAY))[1]
            r.market.watch.overseas = lambda: [dict(symbol='X', last=987654.0)]; r.tick()
            files = [pathlib.Path(f).read_text(encoding='utf-8') for f in glob.glob(r.dir(DAY, '*_prompt.md'))]; self.assertEqual((len(sent), len(files)), (1, 4))
            for p in sent + files:
                for w in ('bars_1m', 'snapshot_id', '987654', '"last"'): self.assertNotIn(w, p)

    def test_leaks_blocked_before_github(self):
        good = ab.test_plan('gpt', 1, DAY); chk = lambda x: ab.validate_plan(good + x, 'gpt', 1, DAY)
        self.assertEqual(chk(''), [])
        rows = ''.join(f'2026-12-28 09:0{i},100,101,99,100,5\n' for i in range(6))
        for x in ('ghp_' + 'a' * 36, 'AIza' + 'b' * 30, 'Authorization: Bearer abcdefghijklmnopqrst', '帳號: 1234567890', '"bars_1m": [1]', '"snapshot_id": "a"', rows, 'x' * 70000):
            self.assertTrue(chk(x), x[:20])
        with mock.patch.dict(os.environ, FUGLE_API_KEY='my-secret-value'): self.assertTrue(chk('my-secret-value'))

    def test_config_rejects_keys_and_ignore_file(self):
        p = os.path.join(self.tmp, 'c.json'); c = ab.load_json(os.path.join(REPO, 'bridge', 'config.example.json'), None)
        ab.save_json(p, c); ab.load_config(p); ab.save_json(p, dict(c, fugle_api_key='abc'))
        with self.assertRaisesRegex(ab.ArenaError, '金鑰'): ab.load_config(p)
        with open(os.path.join(REPO, 'bridge', '.gitignore'), encoding='utf-8') as f: ig = f.read()
        for n in ('config.json', 'arena_data/', 'arena_inbox/', 'arena_feed/'): self.assertIn(n, ig)

    def test_modes_fully_separated(self):
        p = os.path.join(self.tmp, 'c.json'); c = ab.load_json(os.path.join(REPO, 'bridge', 'config.example.json'), None); ab.save_json(p, c)
        a = ab.load_config(p); b = ab.scoped(a, 'live')
        for k in ('data_dir', 'inbox_dir'):
            self.assertTrue(a[k].endswith('test') and b[k].endswith('live')); self.assertNotEqual(os.path.commonpath([a[k], b[k]]), a[k])
        self.assertEqual(ab.scoped(b, 'test')['data_dir'], a['data_dir'])

    def test_no_8000_exposure_or_post(self):
        for f in ('arena_bridge.py', 'arena_tap.py', 'arena_settle.py', 'apply_tap_patch.py'):
            with open(os.path.join(REPO, 'bridge', f), encoding='utf-8') as h: s = h.read()
            self.assertFalse(re.search(r"'0\.0\.0\.0'|\(''\s*,\s*\d*8000|SKOrder|SendFutureOrder|SendStockOrder", s), f)

    def test_one_stuck_ai_does_not_block(self):
        r, gh, log = self.runner(Cal(), '09:21', True); go = threading.Event(); self.addCleanup(go.set)
        r.ask = lambda *a: go.wait(30) and ''; r.patience = .5
        box = os.path.join(self.cfg['inbox_dir'], str(DAY)); os.makedirs(box)
        for ai in ('gpt', 'claude', 'muse'):
            with open(os.path.join(box, f'{ai}_v2.md'), 'w', encoding='utf-8') as f: f.write(ab.test_plan(ai, 2, DAY))
        t = time.time(); r.tick(); r.tick(); self.assertLess(time.time() - t, 5)
        for x in threading.enumerate():                                                               # 電腦很忙時，讓另外三家做完再檢查
            if x.name.endswith('_v2') and x.name != 'gemini_v2': x.join(20)
        self.assertEqual(len(gh.puts), 3)
        self.assertEqual(sum(x.name == 'gemini_v2' for x in threading.enumerate()), 1)                # 卡住的不會重複開

    def test_stricter_plans(self):
        good = T.Formal.PLAN; bad = lambda a, b, sf=None: ab.validate_plan(good.replace(a, b), 'gpt', 1, DAY, sf)
        self.assertEqual(bad('', ''), [])
        for a, b in (('停損: 98', '停損: 106'), ('T2: 110', 'T2: 104'), ('09:15 後 5 分 K 收在 99.5 以上', '看好就買'), ('代號: 2303 聯電', '代號: 聯電'),
                     ('信心: 1', '信心: 9'), ('盤整', '不知道'), ('台指期規則: 無', '台指期規則: 看情況'), ('個股期: 無', '個股期: 無\n個股期: 無')):
            self.assertTrue(bad(a, b), b)
        sf = good.replace('現股當沖:', '現股當沖: 無').replace('個股期: 無', '個股期:'); sf = re.sub(r'(個股期:)\n現股當沖: 無\n((?:  .*\n?)+)', r'\1\n\2\n現股當沖: 無\n', sf)
        self.assertEqual(ab.validate_plan(sf, 'gpt', 1, DAY, {'2303': 'CC'}), []); self.assertIn('不在期交所', str(ab.validate_plan(sf, 'gpt', 1, DAY, {'2408': 'CY'})))


class Feeds(T.Base):
    def test_calendar_never_uses_old_cache(self):
        J = T.CalendarT.J; now = [at('08:00')]; ok = [True]; p = os.path.join(self.tmp, 'h.json')
        def fetch(u):
            if not ok[0]: raise ab.ArenaError('斷線')
            return J
        mk = lambda: ab.Calendar(p, fetch=fetch, clock=lambda: now[0])
        c = mk(); self.assertIs(c.is_trading_day(DAY), True); ok[0] = False; self.assertIs(c.is_trading_day(DAY), True)    # 同一天查過的可以用
        now[0] = at('08:00', date(2026, 12, 29)); self.assertIsNone(mk().is_trading_day(date(2026, 12, 29)))                 # 隔天查不到：停止
        for junk in (None, [], {'data': [['亂碼']]}, {'data': 5}): self.assertIsNone(ab.Calendar(p + 'x', fetch=lambda u: junk, clock=lambda: now[0]).is_trading_day(DAY))

    def test_future_timestamps_rejected(self):
        f = lambda r: ab.finish(r, at('10:00'), Cal().is_trading_day); ok = raw(src=ts('10:00') - 2)
        self.assertEqual(f(ok)['status'], 'fresh')
        for k in (dict(source_ts=ts('10:01')), dict(feed_ts=ts('10:01')), dict(received_ts=ts('11:00')), dict(m1=ok['m1'] + [[int(ts('10:05')), 1, 1, 1, 1, 1]]),
                  dict(m1=[[b[0] * 1000] + b[1:] for b in ok['m1']])):
            r = f(ok | k); self.assertEqual((r['status'], r['usable'], r['last'], r['bars_5m']), ('stale', False, None, []))
        bad = ok['m1'][:-1] + [[ok['m1'][-1][0], 100, 90, 95, 100, 1]]; self.assertFalse(f(ok | {'m1': bad})['usable'])
        ab.save_json(os.path.join(self.cfg['feed_dir'], 'quotes.json'), dict(written_at=time.time() + 600, quotes={}))
        with self.assertRaisesRegex(ab.ArenaError, '未來'): ab.CapitalTap(self.cfg['feed_dir']).load()

    def server(self, plan):
        hits = []
        class H(BaseHTTPRequestHandler):
            def do_GET(s):
                hits.append(time.time()); c, h = plan[min(len(hits), len(plan)) - 1]
                if c == 'drop': s.connection.close(); return
                if c == 'hang': time.sleep(1.2); c = 200
                try:
                    s.send_response(c); [s.send_header(*x) for x in h.items()]; s.end_headers(); s.wfile.write(b'{"symbol":"2303"}')
                except OSError: pass
            def log_message(s, *a): pass
        v = ThreadingHTTPServer(('127.0.0.1', 0), H); v.handle_error = quiet
        threading.Thread(target=v.serve_forever, daemon=True).start(); self.addCleanup(v.server_close); self.addCleanup(v.shutdown)
        return f'http://127.0.0.1:{v.server_port}/', hits

    def test_retries_count_toward_limit(self):
        u, hits = self.server([(429, {}), (500, {}), (200, {})]); f = ab.Fugle(lambda url, **k: ab.http_json(url, local=True, sleep=quiet, **k), rpm=50); f.BASE = u
        with mock.patch.dict(os.environ, FUGLE_API_KEY='k' * 9): f._get('quote/2303')
        self.assertEqual((len(hits), len(f.calls)), (3, 3))
        slept = []; f.rpm = 3; f.sleep = lambda s: (slept.append(s), f.calls.clear())
        with mock.patch.dict(os.environ, FUGLE_API_KEY='k' * 9): f._get('quote/2303')
        self.assertTrue(slept)                                                                      # 重試用掉名額，下一次要等

    def test_drop_timeout_and_retry_after(self):
        go = lambda u, **k: ab.http_json(u, local=True, **k)
        u, h = self.server([('drop', {}), (200, {})]); self.assertTrue(go(u, sleep=quiet)); self.assertEqual(len(h), 2)
        u, h = self.server([('hang', {}), (200, {})]); self.assertTrue(go(u, sleep=quiet, timeout=.4)); self.assertEqual(len(h), 2)
        w = []; u, h = self.server([(429, {'Retry-After': '7'}), (200, {})]); go(u, sleep=w.append); self.assertEqual(w, [7.0])
        u, h = self.server([(429, {'Retry-After': '300'})])
        with self.assertRaises(ab.HttpError): go(u, sleep=w.append)
        self.assertEqual((len(h), w), (1, [7.0]))                                                   # 對方說等 5 分鐘：不硬試


if __name__ == '__main__':
    unittest.main()
