# -*- coding: utf-8 -*-
"""離線測試：python -m unittest discover -s tests（在 bridge 資料夾執行，不連網、不需要金鑰）"""
import base64, hashlib, json, os, sys, tempfile, threading, time, types, unittest, urllib.error, urllib.request
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import apply_tap_patch, arena_bridge as ab, arena_settle as st, arena_tap as tap

DAY = date(2026, 12, 28)                                          # 週一
quiet = lambda *a, **k: None


def at(hm, day=DAY, s=0):
    h, m = map(int, hm.split(':'))
    return datetime(day.year, day.month, day.day, h, m, s, tzinfo=ab.TW)


def ts(hm, day=DAY, s=0):
    return at(hm, day, s).timestamp()


def raw(kind='stock', src=None, **k):
    r = ab.blank('X', kind, None, 't'); r.update(last=100.0, source_ts=src, received_ts=src, **k); return r


class Cal:
    def __init__(self, v=True): self.v = v
    def is_trading_day(self, d): return self.v if d.weekday() < 5 else False


class FakeGitHub:
    def __init__(self): self.files, self.puts, self.fail = {}, [], []
    def sha(self, t): return hashlib.sha1(t.encode()).hexdigest()
    def __call__(self, method, path, body=None):
        cur = self.files.get(path)
        if method == 'GET':
            if cur is None: raise ab.HttpError(404, 'x')
            return {'content': base64.b64encode(cur.encode()).decode(), 'sha': self.sha(cur)}
        mode = self.fail.pop(0) if self.fail else None
        if mode == 'before': raise ab.ArenaError('timeout')
        if mode == 'conflict': raise ab.HttpError(409, 'x')
        if (cur is None) != ('sha' not in body) or (cur is not None and body['sha'] != self.sha(cur)):
            raise ab.HttpError(409, 'x')
        self.files[path] = base64.b64decode(body['content']).decode(); self.puts.append(path)
        if mode == 'after': raise ab.ArenaError('timeout')
        return {'commit': {'sha': f'c{len(self.puts)}'}}


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup); self.tmp = t.name
        p = lambda n: os.path.join(self.tmp, n)
        with open(p('題目.md'), 'w', encoding='utf-8') as f: f.write('RULES')
        ab.save_json(p('sf_list.json'), {'codes': {'2303': {'fc': 'CC'}, '2408': {'fc': 'CY'}}})
        self.cfg = dict(port=0, watch_url='http://127.0.0.1:8000', feed_dir=p('feed'), sf_list=p('sf_list.json'), rules_file=p('題目.md'),
                        data_dir=p('data'), inbox_dir=p('inbox'), stocks=['2303'], futures=['2303'],
                        github=dict(repo='o/r', branch='b', mode='test'),
                        ais={'gemini': dict(mode='api', model='m'), 'gpt': dict(mode='inbox', model='m'),
                             'claude': dict(mode='inbox', model='m'), 'muse': dict(mode='inbox', model='m')},
                        settle=dict(fill='close', target='T1', margin=dict(TMF=None, stock_future_rate=None), balances=dict(stock=100000, future=140000)))


class Quotes(Base):
    def test_freshness(self):
        f = lambda r, hm, cal=True: ab.finish(r, at(hm), Cal(cal).is_trading_day)['status']
        self.assertEqual(f(raw(src=ts('10:00') - 30), '10:00'), 'fresh')
        self.assertEqual(f(raw(src=ts('10:00') - 181), '10:00'), 'stale')
        self.assertEqual(f(raw(src=None), '10:00'), 'stale')
        self.assertEqual(f(raw(src=ts('10:05')), '10:00'), 'stale')              # 時間在未來
        self.assertEqual(f(raw(src=ts('08:00')), '08:00'), 'closed')
        self.assertEqual(f(raw(src=ts('10:00')), '10:00', False), 'closed')       # 休市
        self.assertEqual(f(raw(src=ts('10:00')), '10:00', None), 'closed')        # 不確定
        self.assertEqual(f(raw(kind='index_future', src=ts('08:50')), '08:50'), 'fresh')
        self.assertEqual(f(ab.blank('X', 'stock', '壞了'), '10:00'), 'unavailable')

    def test_5m_only_complete(self):
        m1 = [[int(ts('09:00')) + i * 60, 10 + i, 20 + i, 5 - i, 11 + i, 1] for i in range(8)]
        b = ab.bars5(m1, ts('09:08'))
        self.assertEqual(b, [[int(ts('09:00')), 10, 24, 1, 15, 5]])
        done = ab.finish(raw(src=ts('09:07'), m1=m1), at('09:07', s=30), Cal().is_trading_day)['bars_1m']
        self.assertEqual(len(done), 7)                                            # 09:07 那根還沒走完

    def feed(self, **micro):
        tx = dict(code='TX00', name='台指近', last=38000.0, open=1.0, high=2.0, low=1.0, volume=9, bars=[])
        q = {'TX00': tx}
        if micro: q['TM00'] = dict(tx, code='TM00', name='微台近', volume=55, trade_at=time.time(), received_at=time.time()) | micro
        ab.save_json(os.path.join(self.cfg['feed_dir'], 'quotes.json'), dict(written_at=time.time(), micro='TM00' if micro else None, quotes=q))
        return ab.CapitalTap(self.cfg['feed_dir'])

    def test_micro_never_from_big(self):
        for t in (self.feed(), self.feed(name='台指近'), self.feed(volume=9)):     # 沒代碼／名稱不是微台／和大台一模一樣
            r = t.micro(t.load()); self.assertTrue(r['error']); self.assertIsNone(r['last'])
        t = self.feed(last=38010.0); self.assertEqual(t.micro(t.load())['last'], 38010.0)
        j = t.load(); j['micro'] = 'TX00'
        self.assertTrue(t.micro(j)['error'])

    def test_micro_missing_in_snapshot_even_if_tx_ok(self):
        w = types.SimpleNamespace(tx=lambda: raw('index_future', src=ts('10:00')) | {'id': 'TX'}, overseas=lambda: [])
        m = ab.Market(self.cfg, Cal(), quiet, watch=w, fugle=types.SimpleNamespace(stock=lambda c: raw(src=ts('10:00')) | {'id': c}), clock=lambda: at('10:00'))
        s = m.build(); q = {x['id']: x for x in s['quotes']}
        self.assertEqual((q['TX']['status'], q['TMF']['status'], q['TMF']['last']), ('fresh', 'unavailable', None))
        self.assertEqual(s['sha256'], ab.digest({k: v for k, v in s.items() if k not in ('snapshot_id', 'sha256')}))

    def test_dead_feed(self):
        t = self.feed(last=1.0)
        p = os.path.join(self.cfg['feed_dir'], 'quotes.json'); j = ab.load_json(p, 0); j['written_at'] -= 60; ab.save_json(p, j)
        with self.assertRaises(ab.ArenaError): t.load()

    def test_watch_tx_reads_only_and_detects_demo(self):
        calls = []
        def fetch(url, **k):
            calls.append((url, k)); b = int(ts('10:00'))
            if '/ta/data' in url: return {'m1': [[b, 1, 2, 1, 2, 3]]}
            return {'q': {'TX00': {'name': self.nm, 'last': 38000}}, 'ticks': [['10:00:42', 38000, 1, 1]]}
        self.nm = '台指近'; r = ab.WatchTx('http://127.0.0.1:8000', fetch).tx()
        self.assertEqual(r['source_ts'], ts('10:00', s=42))
        self.nm = '台指期近月(假資料)'; self.assertTrue(ab.WatchTx('http://127.0.0.1:8000', fetch).tx()['error'])
        self.assertTrue(all('payload' not in k and 'method' not in k for _, k in calls))
        with self.assertRaises(ab.ArenaError): ab.WatchTx('http://192.168.1.2:8000')

    def test_fugle_mapping_and_limit(self):
        def fetch(url, headers=None):
            if 'quote' in url: return dict(symbol='2303', name='聯電', lastPrice=82.0, previousClose=81.0, lastUpdated=ts('10:00') * 1e6, bids=[{'price': 81.9}], asks=[], total={'tradeVolume': 5})
            return dict(symbol='2303', data=[dict(date='2026-12-28T09:01:00.000+08:00', open=1, high=2, low=1, close=2, volume=3)])
        slept = []
        with mock.patch.dict(os.environ, FUGLE_API_KEY='k' * 9):
            f = ab.Fugle(fetch, rpm=3, sleep=lambda s: (slept.append(s), f.calls.clear()))
            r = f.stock('2303'); f.stock('2303')
        self.assertEqual((r['last'], r['source_ts'], r['m1'][0][0]), (82.0, ts('10:00'), int(ts('09:01'))))
        self.assertTrue(slept)
        self.assertTrue(f.stock('../x')['error'])


class CalendarT(Base):
    J = {'data': [['2026-01-01', '開國紀念日', ''], ['2026-01-02', '國曆新年開始交易日', ''], ['2026-02-12', '市場無交易，僅辦理結算交割作業', ''], ['115年12月25日', '行憲紀念日', '']]}

    def test_parse_and_fail_closed(self):
        c = ab.Calendar(os.path.join(self.tmp, 'h.json'), ['2026-12-29'], fetch=lambda u: self.J)
        self.assertIs(c.is_trading_day(date(2026, 12, 25)), False)
        self.assertIs(c.is_trading_day(date(2026, 1, 2)), True)
        self.assertIs(c.is_trading_day(date(2026, 2, 12)), False)
        self.assertIs(c.is_trading_day(date(2026, 12, 29)), False)
        self.assertIs(c.is_trading_day(date(2026, 12, 26)), False)
        self.assertIsNone(c.is_trading_day(date(2027, 1, 4)))                     # 明年還沒公布
        def bad(u): raise ab.ArenaError('x')
        self.assertIsNone(ab.Calendar(os.path.join(self.tmp, 'n.json'), fetch=bad).is_trading_day(DAY))


class Net(unittest.TestCase):
    def serve(self, codes):
        hits = []
        class H(BaseHTTPRequestHandler):
            def do_GET(s):
                hits.append(1); c = codes[min(len(hits), len(codes)) - 1]
                s.send_response(c); s.end_headers(); s.wfile.write(b'{"a":1}')
            def log_message(s, *a): pass
        v = ThreadingHTTPServer(('127.0.0.1', 0), H); threading.Thread(target=v.serve_forever, daemon=True).start()
        self.addCleanup(v.server_close); self.addCleanup(v.shutdown)
        return f'http://127.0.0.1:{v.server_port}/', hits

    def test_retry(self):
        u, h = self.serve([500, 429, 200])
        self.assertEqual(ab.http_json(u, local=True, sleep=quiet), {'a': 1}); self.assertEqual(len(h), 3)
        u, h = self.serve([401])
        with self.assertRaises(ab.HttpError): ab.http_json(u, local=True, sleep=quiet)
        self.assertEqual(len(h), 1)

    def test_redact(self):
        with mock.patch.dict(os.environ, FUGLE_API_KEY='SECRET123'):
            self.assertNotIn('SECRET123', ab.redact('x SECRET123')); self.assertNotIn('zzz', ab.redact('http://a/?k=zzz&b=1'))


class Submit(Base):
    def sub(self, mode='test', hm='08:10', gh=None):
        self.gh = gh or FakeGitHub(); c = dict(self.cfg, github=dict(self.cfg['github'], mode=mode))
        return ab.Submitter(c, quiet, clock=lambda: at(hm), call=self.gh)

    def setUp(self):
        super().setUp(); p = mock.patch.object(ab.time, 'sleep', quiet); p.start(); self.addCleanup(p.stop)

    def test_two_versions_all_four(self):
        r = ab.submit_test(self.cfg, quiet, self.sub())
        self.assertEqual(len(r), 8); self.assertTrue(all(x['verified'] and x['path'].startswith('test/') for x in r))

    def test_no_overwrite(self):
        s = self.sub(); p = s.path('gpt', DAY); self.gh.files[p] = '人工作業'
        with self.assertRaises(ab.ArenaError): s.submit('gpt', 1, 'a', DAY)
        with self.assertRaises(ab.ArenaError): s.submit('gpt', 2, 'b', DAY)
        self.assertEqual(self.gh.files[p], '人工作業')
        s.submit('muse', 1, 'a', DAY); self.gh.files[s.path('muse', DAY)] = '有人改過'
        with self.assertRaises(ab.ArenaError): s.submit('muse', 2, 'b', DAY)

    def test_timeout_before_after_conflict(self):
        for mode in ('before', 'after', 'conflict'):
            s = self.sub(); self.gh.fail = [mode]
            self.assertTrue(s.submit('gpt', 1, mode, DAY)['verified']); self.assertEqual(len(self.gh.puts), 1)

    def test_live_guards(self):
        with mock.patch.dict(os.environ, ARENA_LIVE=''), self.assertRaises(ab.ArenaError): self.sub('live')
        with mock.patch.dict(os.environ, ARENA_LIVE='YES'):
            s = self.sub('live'); self.assertEqual(s.path('gpt', DAY), '2026-12-28/gpt.md')
            for bad in (date(2026, 12, 24), date(2026, 12, 29)):
                with self.assertRaises(ab.ArenaError): s.path('gpt', bad)
            with self.assertRaises(ab.ArenaError): s.path('../x', DAY)


class Day(Base):
    """用假時鐘跑完整一天：四家、兩版、結算。"""
    def test_full_day(self):
        self.now = at('07:59'); gh = FakeGitHub(); prompts = {}; asked = []
        clock = lambda: self.now
        w = types.SimpleNamespace(tx=lambda full=False: raw('index_future', src=self.now.timestamp() - 5) | {'id': 'TX'}, overseas=lambda: [])
        cal = Cal(); log = []
        mk = ab.Market(self.cfg, cal, quiet, watch=w, fugle=types.SimpleNamespace(stock=lambda c: raw(src=self.now.timestamp() - 5) | {'id': c}), clock=clock)
        def ask(ai, cfg, prompt): asked.append(prompt); return '```\n' + ab.test_plan(ai, 1 if len(asked) == 1 else 2, DAY) + '```'
        r = ab.Runner(self.cfg, lambda l, e, **k: log.append((l, e, k)), mk, ab.Submitter(self.cfg, quiet, clock=clock, call=gh), clock, ask)
        r.tick(); self.assertFalse(gh.puts)
        box = os.path.join(self.cfg['inbox_dir'], str(DAY)); os.makedirs(box)
        def drop(ai, v, t=None):
            with open(os.path.join(box, f'{ai}_v{v}.md'), 'w', encoding='utf-8') as f: f.write(t or ab.test_plan(ai, v, DAY))
        self.now = at('08:01'); drop('gpt', 1); drop('claude', 1); drop('muse', 1, '亂寫'); r.tick()
        self.assertEqual(len(gh.puts), 3)                                          # muse 不合格，不影響其他家
        self.assertTrue(any(k.get('job') == 'muse_v1' for _, e, k in log if e == 'job_failed'))
        drop('muse', 1); r.next_try.clear(); r.tick(); r.tick(); self.assertEqual(len(gh.puts), 4)
        ids = set()
        for ai in ab.AIS:
            with open(r.dir(DAY, f'{ai}_v1_prompt.md'), encoding='utf-8') as f: p = f.read()
            ids.add(p.split('共用行情快照（四家相同）：\n')[1].split('\n\n')[0])
        self.assertEqual(len(ids), 1)                                              # 四家拿到逐字相同的行情
        self.now = at('09:21')
        for ai in ('gpt', 'claude', 'muse'): drop(ai, 2)
        r.tick(); self.assertEqual(len(gh.puts), 8)
        self.assertTrue(all('修改紀錄' in t for t in gh.files.values()))
        self.now = at('13:51')
        with mock.patch.object(st, 'plans', lambda *a, **k: (None, None)): r.tick(); r.tick()
        self.assertTrue(os.path.exists(r.dir(DAY, 'settle.md')))

    def runner(self, cal, hm, fresh):
        self.now = at(hm); clock = lambda: self.now; gh = FakeGitHub(); log = []
        src = lambda: self.now.timestamp() - (5 if fresh else 9999)
        w = types.SimpleNamespace(tx=lambda: raw('index_future', src=src()) | {'id': 'TX'}, overseas=lambda: [])
        mk = ab.Market(self.cfg, cal, quiet, watch=w, fugle=types.SimpleNamespace(stock=lambda c: raw(src=src())), clock=clock)
        return ab.Runner(self.cfg, lambda l, e, **k: log.append(e), mk, ab.Submitter(self.cfg, quiet, clock=clock, call=gh), clock,
                         lambda *a: ab.test_plan('gemini', 2, DAY)), gh, log

    def test_closed_unknown_and_stale(self):
        for cal, want in ((Cal(False), 'market_closed'), (Cal(None), 'calendar_unknown')):
            r, gh, log = self.runner(cal, '09:21', True); r.tick(); self.assertIn(want, log); self.assertFalse(gh.puts)
        r, gh, log = self.runner(Cal(), '09:21', False); r.tick()                  # 臨時休市／斷線：全部過期就不交
        self.assertIn('job_failed', log); self.assertFalse(gh.puts)

    def test_paid_blocked(self):
        with self.assertRaisesRegex(ab.ArenaError, '付費'): ab.ask_ai('gpt', self.cfg, 'x')


class Api(Base):
    def test_read_only_local(self):
        w = types.SimpleNamespace(tx=lambda: raw('index_future', src=time.time()), overseas=lambda: [])
        mk = ab.Market(self.cfg, Cal(), quiet, watch=w, fugle=types.SimpleNamespace(stock=lambda c: raw(src=time.time())))
        s = ab.make_server(mk, 0); threading.Thread(target=s.serve_forever, daemon=True).start()
        self.addCleanup(s.server_close); self.addCleanup(s.shutdown)
        self.assertEqual(s.server_address[0], '127.0.0.1')
        u = f'http://127.0.0.1:{s.server_port}'
        get = lambda p, **k: ab._local.open(urllib.request.Request(u + p, **k), timeout=5).read()
        with ThreadPool(4) as p: got = p.map(lambda _: get('/v1/snapshot'), range(4))
        self.assertEqual(len(set(got)), 1)                                         # 四家同時讀，逐位元組相同
        self.assertEqual(json.loads(get('/v1/snapshot/' + json.loads(got[0])['snapshot_id'])), json.loads(got[0]))
        for kw, code in ((dict(data=b'{}', method='POST'), 405), (dict(method='DELETE'), 405), (dict(headers={'Host': 'evil.com'}), 403)):
            with self.assertRaises(urllib.error.HTTPError) as e: get('/v1/snapshot', **kw)
            self.assertEqual(e.exception.code, code)


from multiprocessing.pool import ThreadPool


class Q:                                                           # 模擬群益 SKSTOCKLONG
    def __init__(s, code, name, close, qty, hi=None, lo=None, sim=0):
        s.bstrStockNo, s.bstrStockName, s.nClose, s.nTQty, s.nSimulate = code, name, close, qty, sim
        s.nHigh, s.nLow, s.nOpen, s.nRef, s.nBid, s.nAsk = hi or close, lo or close, close, close, close, close


class Tap(Base):
    def setUp(self):
        super().setUp(); self.t = ts('10:00')
        for p in (mock.patch.object(tap, 'FEED', os.path.join(self.tmp, 'feed')), mock.patch.object(tap, 'now_fn', lambda: self.t), mock.patch.object(tap, '_start', quiet)):
            p.start(); self.addCleanup(p.stop)
        for d in (tap._q, tap._bars, tap._alive): d.clear()
        tap._s.update(micro=None, i=0, since=0.0, banned=set(), day='', offered=[], err='')

    def test_bars(self):
        tap.on_quote(Q('TM00', '微台近', 3800000, 10), 100); self.assertFalse(tap._bars)   # 第一筆只是現況，不是成交
        self.t += 10; tap.on_quote(Q('TM00', '微台近', 3801000, 12, hi=3805000), 100)
        self.t += 10; tap.on_quote(Q('TM00', '微台近', 3800500, 15, hi=3805000), 100)
        self.t += 60; tap.on_quote(Q('TM00', '微台近', 3700000, 99, sim=1), 100)            # 試撮
        self.assertEqual(list(tap._bars['TM00'].values()), [[int(ts('10:00')), 38010.0, 38050.0, 38005.0, 38005.0, 5]])

    def test_micro_probe_off_hours_only(self):
        self.assertEqual(tap.wanted(), [])                          # 盤中不試代碼
        self.t = ts('07:00'); self.assertEqual(tap.wanted(), ['TMF00'])
        tap.rejected(); self.assertEqual(tap.wanted(), ['TM00'])
        tap.on_quote(Q('TM00', '台指近', 100, 1), 1); self.assertIsNone(tap._s['micro'])
        tap.on_quote(Q('TM00', '微台近', 100, 1), 1); self.assertEqual(tap._s['micro'], 'TM00')
        self.t = ts('10:00'); self.assertEqual(tap.wanted(), ['TM00'])

    def test_bad_code_withdrawn(self):
        tap._s['micro'] = 'TM00'; tap._save('want.json', {'codes': ['CCF00', 'x;y']})
        self.assertEqual(tap.wanted(), ['TM00', 'CCF00']); tap.rejected(); self.assertEqual(tap.wanted(), ['TM00'])

    def test_never_raises(self):
        tap.on_quote(None, 0); tap.on_quote(object(), 1); tap.rejected()


class Patch(unittest.TestCase):
    SRC = ("health.install()\r\ndef f():\n    p1_seen[s.bstrStockNo] = 1\n    if set(want) == set(p1['sent']):\n        return\n"
           "    p1.update(bad=key, tries=p1['tries'] + 1, sent=[])\n")
    def test_roundtrip_and_refuse(self):
        out = apply_tap_patch.patch(self.SRC)
        self.assertEqual(apply_tap_patch.unpatch(out), self.SRC)
        for bad in (out, self.SRC + 'health.install()\n', self.SRC.replace('p1_seen', 'zz')):
            with self.assertRaises(ValueError): apply_tap_patch.patch(bad)


class Settle(unittest.TestCase):
    OPT = dict(fill='close', target='T1', margin=dict(TMF=35000, stock_future_rate=.162))
    BAL = dict(stock=100000, future=140000)

    def order(self, sec, **k):
        it = {'條件': '09:15 後 5 分 K 收在 101 以上', '動作': '做多', '代號': '2303 聯電', '規格': '一般', '方向': '多', '進場條件': '09:15 後 5 分 K 收在 101 以上',
              '停損': '99', 'T1': '105', 'T2': '110', '出場': '105，或 13:20 時間出場', '失效條件': '10:30 前沒觸發就取消', '理由': 'x'} | k
        return dict(st.parse_order(sec, it), ver=1, start=0, end=1440)

    def bars(self, px, start='09:00'):
        """px：{分鐘位移: (o,h,l,c)}，其他分鐘都是 100。"""
        b, n = int(ts(start)), 270 if start == '09:00' else 300
        rows, last = [], 100
        for i in range(n):
            o, h, l, c = px.get(i, (last,) * 4); last = c
            rows.append([b + i * 60, o, h, l, c, 1])
        return rows

    def run1(self, o, px, start='09:00', bal=None):
        return st.simulate(o, {(o[0]['sec'], o[0]['code']): self.bars(px, start)}, self.OPT, bal or self.BAL)

    def test_stock_profit_and_cost(self):
        r = self.run1([self.order('現股當沖', 進場條件='09:15 後 5 分 K 收在 99.5 以上', 停損='98')], {30: (100, 106, 100, 106)})
        t = r['trades'][0]
        # 進 100 出 105：毛利 5000；手續費 142+149；證交稅 157；滑價 0.5+0.5 元
        self.assertEqual((t['entry_time'], t['exit'], t['gross'], t['fees'], t['slippage'], t['net']), ('09:20', 105, 5000, 448, 1000, 3552))

    def test_same_bar_stop_first_and_gap(self):
        o = lambda: [self.order('現股當沖', 進場條件='09:15 後 5 分 K 收在 99.5 以上', 停損='98')]
        self.assertEqual(self.run1(o(), {30: (100, 106, 97, 100)})['trades'][0]['exit'], 98)
        self.assertEqual(self.run1(o(), {30: (95, 96, 94, 95)})['trades'][0]['exit'], 95)      # 跳空：用開盤價

    def test_caps_and_expiry(self):
        o = [self.order('現股當沖')]
        self.assertFalse(self.run1(o, {24: (102,) * 4})['trades'])                       # 102 元一張超過 10 萬
        self.assertFalse(self.run1([self.order('現股當沖', 進場條件='09:15 後 5 分 K 收在 99.5 以上', 失效條件='09:15 前沒觸發就取消')], {})['trades'])

    def test_micro(self):
        o = self.order('台指期規則', 條件='09:15 後 5 分 K 收在 101 以上')
        r = self.run1([o], {39: (102,) * 4}, '08:45'); t = r['trades'][0]
        self.assertEqual((t['entry_time'], t['exit_time'], t['reason']), ('09:25', '13:20', '時間出場'))
        self.assertEqual(t['slippage'], 20)

    def test_risk_halt(self):
        o = [self.order('台指期規則', 停損='1')]
        r = self.run1(o, {39: (102,) * 4, 60: (50,) * 4}, '08:45', dict(stock=100000, future=100100))
        self.assertTrue(r['accounts']['future']['halted'])

    def test_v2_replaces_untriggered_only(self):
        a = self.order('現股當沖', 進場條件='09:15 後 5 分 K 收在 99.5 以上', 停損='98'); b = dict(a, conds=list(a['conds']))
        a.update(end=565); b.update(ver=2, start=565)
        r = self.run1([a, b], {}); self.assertEqual([t['version'] for t in r['trades']], [1])   # 已觸發，第二版不能再進一次

    def test_vague_is_manual(self):
        for bad in ('看好就買', '09:15 後站穩 101', '回測 100-102 區間，且 5 分 K 收盤>=101'):
            with self.assertRaises(st.Manual): self.order('現股當沖', 進場條件=bad)

    def test_mini_not_replaced_by_standard(self):
        self.assertEqual(self.order('個股期')['size'], 2000)
        with self.assertRaises(st.Manual): self.order('個股期', 規格='小型')

    def test_deterministic(self):
        f = lambda: self.run1([self.order('現股當沖', 進場條件='09:15 後 5 分 K 收在 99.5 以上', 停損='98')], {50: (100, 106, 100, 106)})
        self.assertEqual(f(), f())


class NoOrder(unittest.TestCase):
    def test_no_trading_code(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for f in ('arena_bridge.py', 'arena_tap.py', 'arena_settle.py'):
            with open(os.path.join(root, f), encoding='utf-8') as h: t = h.read()
            for w in ('SKOrder', 'SendStock', 'SendFuture', 'comtypes', "'0.0.0.0'"): self.assertNotIn(w, t)


if __name__ == '__main__':
    unittest.main()
