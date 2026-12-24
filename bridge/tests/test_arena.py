# -*- coding: utf-8 -*-
"""離線測試：python -m unittest discover -s tests（在 bridge 資料夾執行，不連網、不需要金鑰）"""
import base64, json, os, sys, tempfile, textwrap, threading, time, types, unittest, urllib.error, urllib.parse, urllib.request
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
    r = ab.blank('X', kind, None, 't'); r.update(last=100.0, source_ts=src, received_ts=src, feed_ts=src)
    if src and 'm1' not in k:                                     # 預設給一份從開盤到現在都完整的 K 線
        s = ab.session_of(kind, src)
        r['m1'] = [[t, 100, 100, 100, 100, 1] for t in range(int(s[0]), int(src) // 60 * 60 + 60, 60)] if s else []
    r.update(k); return r


def entry(code='TM01', **k):
    return dict(code=code, name='微台01', kind='micro_future', product='TMF', month='202701', last_trading_day='2027-01-20', approved=True) | k | dict(
        evidence=k.get('evidence', dict(date='20261225', product=k.get('product', 'TMF'), month=k.get('month', '202701'))),
        official=k.get('official', dict(month=k.get('month', '202701'), last_trading_day=k.get('last_trading_day', '2027-01-20'))))


class Stocks:
    """假富果。"""
    def __init__(self, src): self.src = src
    def stock(self, c): return raw(src=self.src()) | {'id': c}
    def settle_cover(self, rows): return rows


class Cal:
    def __init__(self, v=True): self.v = v
    def is_trading_day(self, d): return self.v if d.weekday() < 5 else False


class FakeGitHub:
    """模擬 GitHub：檔案、commit 紀錄、權限。fail 可以排定下一次寫入怎麼壞。"""
    def __init__(self, clock=lambda: at('08:10')):
        self.clock, self.files, self.log, self.puts, self.fail, self.hook = clock, {}, [], [], [], None
        self.repo = dict(full_name='o/r', default_branch='main', permissions={'push': True}, archived=False)
    def add(self, path, text, msg='人工'):
        self.files[path] = text; self.log.append((path, msg, self.clock()))
    def __call__(self, method, rel, body=None, timeout=20):
        u = urllib.parse.urlsplit(rel); p = urllib.parse.unquote(u.path); q = urllib.parse.parse_qs(u.query)
        if method == 'GET':
            if p == '': return self.repo
            if p.startswith('/branches/'): return {'name': p[10:]}
            if p == '/commits':
                return [{'sha': f'c{i}', 'commit': {'message': m, 'committer': {'date': d.isoformat()}}}
                        for i, (f, m, d) in reversed(list(enumerate(self.log))) if f == q['path'][0]]
            p = p.removeprefix('/contents/')
            if p not in self.files: raise ab.HttpError(404, 'x')
            return {'sha': ab.blob_sha(self.files[p])}
        assert method == 'PUT' and 'sha' not in body, '不准覆蓋'
        p = p.removeprefix('/contents/'); mode = self.fail.pop(0) if self.fail else None
        if self.hook: self.hook(p)
        if mode == 'before': raise ab.ArenaError('timeout')
        if mode == '500': raise ab.HttpError(502, 'x')
        if p in self.files: raise ab.HttpError(422, 'sha missing')
        self.add(p, base64.b64decode(body['content']).decode(), body['message']); self.puts.append(p)
        if mode == 'after': raise ab.ArenaError('timeout')
        return {}


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(); self.addCleanup(t.cleanup); self.tmp = t.name
        p = lambda n: os.path.join(self.tmp, n)
        with open(p('題目.md'), 'w', encoding='utf-8') as f: f.write('RULES')
        ab.save_json(p('sf_list.json'), {'codes': {'2303': {'fc': 'CC'}, '2408': {'fc': 'CY'}}})
        self.cfg = dict(allow_ai_market_data=True, port=0, watch_url='http://127.0.0.1:8000', feed_dir=p('feed'), sf_list=p('sf_list.json'), rules_file=p('題目.md'),
                        data_dir=p('data'), inbox_dir=p('inbox'), stocks=['2303'], futures=['2303'],
                        github=dict(repo='o/r', branch='b', mode='test'),
                        ais={'gemini': dict(mode='api', model='m'), 'gpt': dict(mode='inbox', model='m'),
                             'claude': dict(mode='inbox', model='m'), 'muse': dict(mode='inbox', model='m')},
                        settle=dict(fill='close', target='T1', rules_confirmed=True, close_bar='13:30', margin=dict(day=str(DAY), TMF=None),
                                    opening=dict(day=str(DAY), ais={a: dict(stock=100000, future=140000, out=False) for a in ab.AIS}), balances=dict(stock=100000, future=140000)))


class Quotes(Base):
    def st(self, r, hm, cal=True): return ab.finish(r, at(hm), Cal(cal).is_trading_day)['status']

    def test_status(self):
        f = self.st
        self.assertEqual(f(raw(src=ts('10:00') - 30), '10:00'), 'fresh')
        self.assertEqual(f(raw(src=ts('10:00') - 400), '10:00'), 'outage')                 # 來源整個沒更新
        full = list(range(int(ts('09:00')), int(ts('10:00')), 60))
        quiet_ = raw(src=ts('09:50'), feed_ts=ts('10:00') - 2, cover=full)
        self.assertEqual(f(quiet_, '10:00'), 'no_recent_trade')                            # 有連線、只是沒成交
        self.assertEqual(f(quiet_ | {'cover': None}, '10:00'), 'missing')                  # 不能證明沒成交＝缺資料
        self.assertEqual(f(quiet_ | {'cover': full[:-20]}, '10:00'), 'missing')
        self.assertEqual(f(raw(src=None), '10:00'), 'stale')
        self.assertEqual(f(raw(src=ts('10:05')), '10:00'), 'stale')
        self.assertEqual(f(raw(src=ts('08:00')), '08:00'), 'closed')
        self.assertEqual(f(raw(src=ts('10:00')), '10:00', False), 'closed')
        self.assertEqual(f(raw(src=ts('10:00')), '10:00', None), 'closed')
        self.assertEqual(f(raw(kind='index_future', src=ts('08:50')), '08:50'), 'fresh')
        self.assertEqual(f(ab.blank('X', 'stock', '壞了'), '10:00'), 'unavailable')

    def test_only_fresh_is_usable(self):
        for src, want in ((ts('10:00') - 5, True), (ts('10:00') - 400, False), (None, False)):
            self.assertIs(ab.finish(raw(src=src), at('10:00'), Cal().is_trading_day)['usable'], want)

    def test_minute_states(self):
        m1 = [[0, 1, 1, 1, 1, 1], [120, 1, 1, 1, 1, 1]]
        self.assertEqual(list(ab.minute_states(m1, None, 0, 180).values()), ['trade', 'missing', 'trade'])
        self.assertEqual(list(ab.minute_states(m1, [0, 60], 0, 180).values()), ['trade', 'no_trade', 'outage'])   # 中斷過的分鐘，有 K 棒也不算數

    def test_5m_only_complete(self):
        b = int(ts('09:00')); m1 = [[b + i * 60, 10 + i, 20 + i, 5 - i, 11 + i, 1] for i in range(12)]
        ok = {b + i * 60: 'trade' for i in range(12)}
        self.assertEqual(ab.bars5(m1, b + 720, ok), [[b, 10, 24, 1, 15, 5], [b + 300, 15, 29, -4, 20, 5]])
        self.assertEqual(len(ab.bars5(m1, b + 599, ok)), 1)                                # 差一秒也不算走完
        for bad in ('outage', 'missing', None):
            self.assertEqual(ab.bars5(m1, b + 720, ok | {b + 60: bad})[0][0], b + 300)     # 缺一分鐘，那根就不給
        self.assertEqual(ab.bars5(m1[:1] + m1[2:], b + 720, ok | {b + 60: 'no_trade'})[0][5], 4)

    def feed(self, white=(), **q):
        tx = dict(code='TX00', name='台指近', last=38000.0, open=1.0, high=2.0, low=1.0, volume=9, bars=[])
        qs = {'TX00': tx}
        if q: qs['TM01'] = dict(tx, code='TM01', name='微台01', last=38010.0, volume=55, trade_at=1, received_at=1) | q
        ab.save_json(os.path.join(self.cfg['feed_dir'], 'quotes.json'), dict(written_at=time.time(), feed_at=time.time(), quotes=qs))
        tap_ = ab.CapitalTap(self.cfg['feed_dir']); tap_.white.save(list(white)); return tap_

    def micro(self, t): return t.future(t.load(), 'micro_future', DAY, None, Cal())

    def test_micro_whitelist(self):
        self.assertEqual(self.micro(self.feed([entry()], volume=55))['last'], 38010.0)
        cases = {'空白名單': [], '未核准': [entry(approved=False)], '小台': [entry(product='MXF')], '大台代碼': [entry(code='TX01')],
                 '小台代碼': [entry(code='MTX01')], '沒有證據': [entry(evidence=None)], '遠月': [entry(month='202702', last_trading_day='2027-02-17')],
                 '過期': [entry(month='202612', last_trading_day='2026-12-16')], '月份對不上': [entry(last_trading_day='2027-03-17')]}
        for name, w in cases.items():
            r = self.micro(self.feed(w, volume=55)); self.assertTrue(r['error'], name); self.assertIsNone(r['last'], name)

    def test_micro_name_and_alias(self):
        for q in (dict(name='微型小台'), dict(name='台指近'), dict(volume=9, last=38000.0)):  # 名稱含「微」但不是白名單那個；和大台一模一樣
            r = self.micro(self.feed([entry()], **q)); self.assertTrue(r['error']); self.assertIsNone(r['last'])
        r = self.micro(self.feed([entry()])); self.assertIn('沒有 TM01', r['error'])

    def test_stock_future(self):
        w = [entry('CC01', name='聯電期01', kind='stock_future', product='CCF', stock='2303', shares=2000)]
        t = self.feed(w); self.assertIn('沒有 CC01', t.future(t.load(), 'stock_future', DAY, '2303', Cal())['error'])
        self.assertIn('白名單沒有', t.future(t.load(), 'stock_future', DAY, '2408', Cal())['error'])

    def test_micro_missing_in_snapshot_even_if_tx_ok(self):
        w = types.SimpleNamespace(tx=lambda: raw('index_future', src=ts('10:00')) | {'id': 'TX'}, overseas=lambda: [])
        m = ab.Market(self.cfg, Cal(), quiet, watch=w, fugle=Stocks(lambda: ts('10:00')), clock=lambda: at('10:00'))
        s = m.build(); q = {x['id']: x for x in s['quotes']}
        self.assertEqual((q['TX']['status'], q['TMF']['status'], q['TMF']['last']), ('fresh', 'unavailable', None))
        self.assertEqual(s['sha256'], ab.digest({k: v for k, v in s.items() if k not in ('snapshot_id', 'sha256')}))

    def test_dead_or_disabled_feed(self):
        t = self.feed()
        p = os.path.join(self.cfg['feed_dir'], 'quotes.json'); j = ab.load_json(p, 0); j['written_at'] -= 60; ab.save_json(p, j)
        with self.assertRaises(ab.ArenaError): t.load()
        t = self.feed(); t.load(); ab.save_json(os.path.join(self.cfg['feed_dir'], 'DISABLED'), {})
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
        def fetch(url, headers=None, before=None):
            before()
            if 'quote' in url: return dict(symbol='2303', date='2026-12-28', name='聯電', lastPrice=82.0, previousClose=81.0, lastUpdated=ts('10:00') * 1e6, bids=[{'price': 81.9}], asks=[], total={'tradeVolume': 3})
            return dict(symbol='2303', date=self.cd, data=[dict(date='2026-12-28T09:01:00.000+08:00', open=1, high=2, low=1, close=2, volume=3)])
        slept = []; self.cd = '2026-12-28'
        with mock.patch.dict(os.environ, FUGLE_API_KEY='k' * 9):
            f = ab.Fugle(fetch, rpm=3, sleep=lambda s: (slept.append(s), f.calls.clear()))
            r = f.stock('2303'); f.stock('2303')
        self.assertEqual((r['last'], r['source_ts'], r['m1'][0][0]), (82.0, ts('10:00'), int(ts('09:01'))))
        self.assertTrue(slept)
        self.assertTrue(f.stock('../x')['error'])
        f.settle_cover([r]); self.assertEqual(len(r['cover']), 60)                 # 總量相符：空白分鐘確認是沒成交
        r2 = dict(r, volume_ok=False, cover=None); f.settle_cover([r2]); self.assertIsNone(r2['cover'])
        with mock.patch.dict(os.environ, FUGLE_API_KEY='k' * 9):
            self.cd = '2026-12-24'; self.assertTrue(f.stock('2303')['error'])      # 報價和 K 線不同天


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
    W1, W2 = (ab.V1_OPEN, ab.V1_END), (ab.V2_OPEN, ab.V2_END)

    def sub(self, mode='test', hm='08:10', branch=None):
        self.now = at(hm); self.gh = FakeGitHub(lambda: self.now)
        c = dict(self.cfg, github=dict(repo='o/r', branch=branch or ('main' if mode == 'live' else 'b'), mode=mode))
        return ab.Submitter(c, quiet, clock=lambda: self.now, api=self.gh, sleep=quiet)

    def go(self, s, ai='gpt', v=1, window=W1, text=None, day=DAY):
        return s.submit(ai, v, text or ab.test_plan(ai, v, DAY), day)     # 時段由版本決定，window 只用來標示情境

    def live(self, **k):
        p = mock.patch.dict(os.environ, ARENA_LIVE='YES'); p.start(); self.addCleanup(p.stop); return self.sub('live', **k)

    def test_two_versions_all_four(self):
        r = ab.submit_test(self.cfg, quiet, self.sub())
        self.assertEqual(len({x['path'] for x in r}), 8); self.assertTrue(all(x['verified'] and x['path'].startswith('test/') for x in r))

    def test_never_overwrites(self):
        s = self.live()
        for text in ('人工作業', ab.test_plan('gpt', 1, DAY)):                              # 內容完全相同也不能當成自己交的
            self.gh.files.clear(); self.gh.log.clear(); self.gh.add('2026-12-28/gpt.md', text)
            with self.assertRaisesRegex(ab.ArenaError, '不覆蓋'): self.go(s)
            self.assertEqual(self.gh.files['2026-12-28/gpt.md'], text)
        self.assertFalse(self.gh.puts); self.assertFalse(os.path.exists(os.path.join(self.tmp, 'data', 'submissions.jsonl')))

    def test_live_v2_is_a_new_file(self):
        s = self.live(); self.go(s); first = self.gh.files['2026-12-28/gpt.md']; self.now = at('09:25')
        self.assertEqual(self.go(s, v=2, window=self.W2)['path'], '2026-12-28/gpt_v2.md')
        self.assertEqual(self.gh.files, {'2026-12-28/gpt.md': first, '2026-12-28/gpt_v2.md': ab.test_plan('gpt', 2, DAY)})
        s = self.live(hm='09:25'); os.remove(s.receipts); self.gh.add('2026-12-28/gpt_v2.md', '別人的第二版')
        with self.assertRaisesRegex(ab.ArenaError, '不覆蓋'): self.go(s, v=2, window=self.W2)

    def test_live_settle_reads_both_files(self):
        cfg = dict(self.cfg, ais={'gpt': dict(mode='inbox')}, github=dict(repo='o/r', branch='main', mode='live')); seen = []
        files = {'2026-12-28/gpt.md': [(at('08:10'), ab.test_plan('gpt', 1, DAY))], '2026-12-28/gpt_v2.md': [(at('09:25'), ab.test_plan('gpt', 2, DAY))]}
        with mock.patch.object(st, 'history', lambda repo, br, p, day, token='': (seen.append(p), files[p])[1]):
            st.run_day(types.SimpleNamespace(cfg=cfg, market=None, clock=lambda: at('13:55'), log=quiet, cal=Cal()), DAY)
        r = ab.load_json(os.path.join(cfg['data_dir'], str(DAY), 'settle.json'), {})['result']['gpt']
        self.assertEqual((seen, r['has_v1'], r['has_v2']), (list(files), True, True))

    def test_no_duplicate(self):
        for v, hm, w in ((1, '08:10', self.W1), (2, '09:25', self.W2)):
            s = self.sub(hm=hm); self.go(s, v=v, window=w)
            with self.assertRaisesRegex(ab.ArenaError, '已經交過'): self.go(s, v=v, window=w)
            os.remove(s.receipts)                                                          # 收據不見了也不能重複交
            with self.assertRaises(ab.ArenaError): self.go(s, v=v, window=w)
            self.assertEqual(len(self.gh.puts), 1)

    def test_lost_response(self):
        for mode in ('before', 'after', '500'):
            s = self.sub(); self.gh.fail = [mode]
            self.assertTrue(self.go(s, text=ab.test_plan('gpt', 1, DAY))['verified'], mode); self.assertEqual(len(self.gh.puts), 1)
            os.remove(s.receipts)

    def test_crash_then_resume(self):
        s = self.sub(); self.gh.fail = ['after']
        with mock.patch.object(s, 'owned', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt): self.go(s)
        self.assertTrue(self.go(s)['verified']); self.assertEqual(len(self.gh.puts), 1)

    def test_race_with_other_writer(self):
        s = self.sub(); same = ab.test_plan('gpt', 1, DAY)
        self.gh.hook = lambda p: self.gh.files.get(p) or self.gh.add(p, same)              # 檢查完、寫入前被別人搶先，內容還一樣
        with self.assertRaisesRegex(ab.ArenaError, '不覆蓋'): self.go(s)
        self.assertFalse(self.gh.puts)

    def test_deadline(self):
        for hm, w in (('07:59', self.W1), ('08:30', self.W1), ('09:30', self.W2), ('09:10', self.W2)):
            s = self.sub(hm=hm)
            with self.assertRaises(ab.ArenaError): self.go(s, v=1 if w is self.W1 else 2, window=w)
            self.assertFalse(self.gh.puts)
        s = self.sub(hm='08:29'); self.gh.fail = ['before']; n = []
        self.gh.hook = lambda p: (n.append(p), setattr(self, 'now', at('08:29', s=50)))    # 第一次失敗後已接近截止：不能再送
        with self.assertRaisesRegex(ab.ArenaError, '截止'): self.go(s)
        self.assertEqual(len(n), 1)

    def test_written_but_confirmed_after_deadline(self):
        s = self.sub(hm='08:29'); self.gh.hook = lambda p: setattr(self, 'now', at('08:29', s=50)); real, n = s.owned, []
        s.owned = lambda *a: (n.append(1), real(*a) if len(n) > 3 else None)[1]             # GitHub 的紀錄晚一點才查得到
        self.assertTrue(self.go(s)['verified']); self.assertEqual(len(self.gh.puts), 1)

    def test_recheck_every_retry(self):
        s = self.sub(); self.gh.fail = ['before']; n = []
        self.gh.hook = lambda p: (n.append(p), self.gh.repo.update(permissions={'push': False}))
        with self.assertRaisesRegex(ab.ArenaError, '權限'): self.go(s)
        self.assertEqual(len(n), 1)

    def test_late_commit_flagged(self):
        s = self.sub(hm='08:29'); self.gh.hook = lambda p: setattr(self, 'now', at('08:31'))
        self.assertTrue(self.go(s)['late'])

    def test_identity(self):
        s = self.live(); good = ab.test_plan('gpt', 1, DAY)
        for kw in (dict(ai='claude', text=good), dict(v=2, text=good), dict(day=date(2026, 12, 24)), dict(text=good.replace('2026-12-28', '2026-12-24'))):
            with self.assertRaises(ab.ArenaError): self.go(s, **kw)
        with self.assertRaises(ab.ArenaError): s.path('../x', 1, DAY)
        self.assertFalse(self.gh.puts)

    def test_mode_branch_stop(self):
        with mock.patch.dict(os.environ, ARENA_LIVE=''), self.assertRaises(ab.ArenaError): self.sub('live')
        with self.assertRaises(ab.ArenaError): self.sub('test', branch='main')
        with self.assertRaisesRegex(ab.ArenaError, '預設分支'): self.go(self.live(branch='other'))
        s = self.sub(); self.gh.repo['default_branch'] = 'b'
        with self.assertRaisesRegex(ab.ArenaError, '預設分支'): self.go(s)
        s = self.sub(); self.gh.repo['full_name'] = 'x/y'
        with self.assertRaises(ab.ArenaError): self.go(s)
        s = self.sub(); ab.save_json(s.stop_file, {})
        with self.assertRaisesRegex(ab.ArenaError, '停用'): self.go(s)

    def test_no_overwrite_code(self):
        with open(ab.__file__, encoding='utf-8') as f: src = f.read()
        self.assertEqual(src.count("self.api('PUT'"), 1); self.assertNotIn("body['sha']", src); self.assertNotIn("'DELETE'", src)


class Day(Base):
    """用假時鐘跑完整一天：四家、兩版、結算。"""
    def test_full_day(self):
        self.now = at('07:59'); gh = FakeGitHub(lambda: self.now); prompts = {}; asked = []
        clock = lambda: self.now
        w = types.SimpleNamespace(tx=lambda: raw('index_future', src=self.now.timestamp() - 5) | {'id': 'TX'}, overseas=lambda: [])
        cal = Cal(); log = []
        mk = ab.Market(self.cfg, cal, quiet, watch=w, fugle=Stocks(lambda: self.now.timestamp() - 5), clock=clock)
        def ask(ai, cfg, prompt): asked.append(prompt); return '```\n' + ab.test_plan(ai, 1 if len(asked) == 1 else 2, DAY) + '```'
        r = ab.Runner(self.cfg, lambda l, e, **k: log.append((l, e, k)), mk, ab.Submitter(self.cfg, quiet, clock=clock, api=gh, sleep=quiet), clock, ask)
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
        self.assertEqual(sum('修改紀錄' in t for t in gh.files.values()), 4)
        self.assertEqual(len(set(gh.puts)), 8)
        self.now = at('13:51')
        state = lambda: ab.load_json(r.state_path, {})[str(DAY)]
        with mock.patch.object(st, 'history', lambda *a, **k: []):
            r.tick(); self.assertNotIn('settle', state())                          # 沒有作業＝不能結算，先重試
            self.now = at('14:46'); r.next_try.clear(); r.tick()
        self.assertIs(state()['settle']['ready'], False)

    def runner(self, cal, hm, fresh):
        self.now = at(hm); clock = lambda: self.now; gh = FakeGitHub(clock); log = []
        src = lambda: self.now.timestamp() - (5 if fresh else 9999)
        w = types.SimpleNamespace(tx=lambda: raw('index_future', src=src()) | {'id': 'TX'}, overseas=lambda: [])
        mk = ab.Market(self.cfg, cal, quiet, watch=w, fugle=Stocks(src), clock=clock)
        return ab.Runner(self.cfg, lambda l, e, **k: log.append(e), mk, ab.Submitter(self.cfg, quiet, clock=clock, api=gh, sleep=quiet), clock,
                         lambda *a: ab.test_plan('gemini', 2, DAY)), gh, log

    def test_closed_unknown_and_stale(self):
        for cal, want in ((Cal(False), 'market_closed'), (Cal(None), 'calendar_unknown')):
            r, gh, log = self.runner(cal, '09:21', True); r.tick(); self.assertIn(want, log); self.assertFalse(gh.puts)
        r, gh, log = self.runner(Cal(), '09:21', False); r.tick()                  # 臨時休市／斷線：全部過期就不交
        self.assertIn('job_failed', log); self.assertFalse(gh.puts)

    def test_disabled(self):
        r, gh, log = self.runner(Cal(), '09:21', True); ab.save_json(r.sub.stop_file, {}); r.tick()
        self.assertEqual(log, ['disabled']); self.assertFalse(gh.puts)

    def test_paid_blocked(self):
        with self.assertRaisesRegex(ab.ArenaError, '付費'): ab.ask_ai('gpt', self.cfg, 'x')


class Api(Base):
    def test_read_only_local(self):
        w = types.SimpleNamespace(tx=lambda: raw('index_future', src=time.time()), overseas=lambda: [])
        mk = ab.Market(self.cfg, Cal(), quiet, watch=w, fugle=Stocks(lambda: time.time()))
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


class TapBase(Base):
    def setUp(self):
        super().setUp(); self.t = ts('10:00'); tap._reset(); self.addCleanup(tap._reset)
        for p in (mock.patch.object(tap, 'FEED', self.cfg['feed_dir']), mock.patch.object(tap, 'now_fn', lambda: self.t), mock.patch.object(tap, 'start', quiet)):
            p.start(); self.addCleanup(p.stop)

    def white(self, *codes):
        ab.Whitelist(tap.FEED).save([entry(c) for c in codes]); tap._config()

    def tick(self, sec, qty=None, code='TM01', close=100, **k):
        self.t += sec; self.n = qty if qty is not None else self.n + 1; tap.on_quote(Q(code, 'n', close, self.n, **k), 1)

    def out(self, code='TM01'): tap.drain(); return tap.dump()['quotes'][code]


class TapData(TapBase):
    def test_bars_and_simulated(self):
        self.tick(0, 10); self.tick(5, 12, close=101, hi=105); self.tick(5, 15, close=102, hi=105); self.tick(1, 99, close=50, sim=1)
        self.assertEqual(self.out()['bars'], [[int(ts('10:00')), 101.0, 105.0, 101.0, 102.0, 5]])   # 第一筆是現況、試撮不算成交

    def test_no_trade_vs_outage(self):
        self.tick(0, 1)
        for _ in range(12 * 3): self.tick(5, 1)                                             # 三分鐘有報價、沒成交
        o = self.out(); self.assertEqual(o['bars'], []); self.assertEqual([x - ts('10:00') for x in o['cover']], [60, 120])
        self.tick(130, 50)                                                                  # 中斷 130 秒，回來時量跳了
        for _ in range(12): self.tick(5)
        self.t += 60; self.tick(0)
        o = self.out(); m = {int(x - ts('10:00')) // 60 for x in o['cover']}
        self.assertFalse({3, 4, 5} & m)                                                     # 中斷的分鐘都不算完整

    def test_open_not_flagged(self):
        self.t = ts('08:30'); self.tick(0, 900); self.tick(15 * 60 + 1, 5)                  # 開盤前很安靜、開盤量重新起算
        for _ in range(13): self.tick(5)
        o = self.out(); self.assertIn(int(ts('08:45')), o['cover']); self.assertEqual(o['bars'][0][0], int(ts('08:45'))); self.assertGreaterEqual(o['bars'][0][5], 5)

    def test_queue_overflow(self):
        with mock.patch.object(tap, 'QUEUE_MAX', 2):
            for _ in range(5): self.tick(1, 1)
        tap.drain(); self.assertEqual(tap.dump()['quotes'], {})


class TapSubscribe(TapBase):
    BASE = ['TSEA', 'OTCA', 'TX00', '6123']

    def test_only_approved_and_base_first(self):
        ab.Whitelist(tap.FEED).save([entry('TM01'), entry('TM02', approved=False), entry('TM03', last_trading_day='2026-12-16')]); tap._config()
        self.assertEqual(tap.merge(self.BASE, dict(sent=[], bad='')), self.BASE + ['TM01'])
        full = [str(i) for i in range(95)]; self.assertEqual(tap.merge(full, dict(sent=[], bad='')), full)     # 位子不夠：旁路讓出

    def test_trial_only_off_session(self):
        ab.save_json(os.path.join(tap.FEED, 'trial.json'), {'code': 'ZZ99'}); tap._config(); p = dict(sent=[], bad='')
        fri, sat, sun = date(2027, 1, 8), date(2027, 1, 9), date(2027, 1, 10)
        for hm, d, ok in (('08:30', DAY, 0), ('10:00', DAY, 0), ('13:44', DAY, 0), ('13:55', DAY, 1), ('14:55', DAY, 0), ('15:00', DAY, 0), ('23:00', DAY, 0),
                          ('03:00', DAY, 0), ('06:00', DAY, 1), ('23:00', fri, 0), ('03:00', sat, 0), ('09:00', sat, 1), ('20:00', sun, 1)):
            self.t = ts(hm, d); self.assertEqual('ZZ99' in tap.merge(self.BASE, p), bool(ok), (hm, d))

    def test_trial_capture(self):
        ab.save_json(os.path.join(tap.FEED, 'trial.json'), {'code': 'TM01'}); tap._config(); self.t = ts('13:55')
        tap.merge(self.BASE, dict(sent=[], bad='')); self.tick(1, 5); tap.drain(); tap._trial()
        self.assertEqual(tap._load('trials.json', {})['TM01']['result'], 'captured'); self.assertFalse(os.path.exists(tap._path('trial.json')))

    def test_kill_switch_and_breaker(self):
        self.white('TM01'); p = dict(sent=[], bad=''); ab.save_json(tap._path('DISABLED'), {}); tap._config()
        self.assertEqual(tap.merge(self.BASE, p), self.BASE); self.tick(0, 1); self.assertFalse(tap._dq)
        os.remove(tap._path('DISABLED')); tap._config(); self.assertIn('TM01', tap.merge(self.BASE, p))
        tap._s['errs'] = tap.MAX_ERR; tap._config(); self.assertEqual(tap.merge(self.BASE, p), self.BASE)

    def test_never_raises_or_blocks(self):
        tap.on_quote(None, 0); tap.on_quote(object(), 1)
        self.assertEqual(tap.merge(self.BASE, None), self.BASE); self.assertFalse(tap.recover(None, None, None, None))
        with tap._lock, mock.patch('builtins.open', side_effect=AssertionError('主執行緒不准碰檔案')):
            self.white_ok = tap.merge(self.BASE, dict(sent=[], bad='')); self.tick(0, 1)
            tap.recover(lambda l: 0, dict(sent=self.BASE), self.BASE + ['TM01'], self.BASE)


# 和 watch_tx.py 的 page1_sync 相同的骨架，用來驗證套上掛勾後的真實流程
SKELETON = '''
def health(): pass
health.install()
def quote(s, d):
    p1_seen[s.bstrStockNo] = 1
def page1_sync():
    want = list(BASE)
    if set(want) == set(p1['sent']):
        return
    key = ','.join(want)
    if p1['bad'] == key:
        if p1['tries'] >= 3:
            return
    else:
        p1.update(bad='', tries=0)
    rc = _rc(skQ.SKQuoteLib_RequestStocks(1, key))
    if rc == 0:
        p1['sent'] = want
    else:
        p1.update(bad=key, tries=p1['tries'] + 1, sent=list(CODES))
        skQ.SKQuoteLib_RequestStocks(1, ','.join(CODES))
'''


class Patch(TapBase):
    def env(self, valid, base, src=None):
        self.reqs, self.base, self.valid = [], base, valid
        def req(_, k):
            ok = set(k.split(',')) <= self.valid; self.reqs.append((k.split(','), ok)); return 0 if ok else 3021
        code = (src or apply_tap_patch.patch(SKELETON)).replace('health.install()', '')
        g = dict(BASE=base, CODES=['TX00'], p1=dict(sent=['TX00'], bad='', tries=0), p1_seen={}, _rc=lambda r: r,
                 skQ=types.SimpleNamespace(SKQuoteLib_RequestStocks=req))
        exec(code, g); return g

    def test_roundtrip_and_refuse(self):
        out = apply_tap_patch.patch(SKELETON)
        self.assertEqual(apply_tap_patch.unpatch(out), SKELETON)
        for bad in (out, SKELETON + 'health.install()\n', SKELETON.replace('p1_seen', 'zz')):
            with self.assertRaises(ValueError): apply_tap_patch.patch(bad)

    def test_new_code_rejected_restores_last_good(self):
        self.white('TM01'); g = self.env({'TX00', '6123', 'TM01'}, ['TX00', '6123']); g['page1_sync']()
        good = ['TX00', '6123', 'TM01']; self.assertEqual(g['p1']['sent'], good)
        self.white('TM01', 'BAD1'); g['page1_sync']()
        self.assertEqual(self.reqs[-2:], [(good + ['BAD1'], False), (good, True)])          # 立刻恢復上一份成功的「完整」名單
        self.assertEqual(g['p1']['sent'], good)
        for _ in range(3): self.t += 11; g['page1_sync']()
        self.assertEqual(sum('BAD1' in k for k, _ in self.reqs), 1)                          # 壞代碼不再試
        self.assertEqual(g['p1']['sent'], good)                                              # 原本正常的微台也沒被退掉
        self.assertTrue(all('6123' in k for k, _ in self.reqs))                              # 從頭到尾沒有丟掉原本的商品

    def test_reconnect_failure_is_not_a_bad_code(self):
        self.white('TM01'); g = self.env({'TX00', '6123', 'TM01'}, ['TX00', '6123']); g['page1_sync'](); g['page1_sync']()
        keep, self.valid = self.valid, set(); g['p1'].update(sent=['TX00'], bad='', tries=0); g['page1_sync']()   # 重新連線後還沒好
        self.valid = keep
        for _ in range(8): self.t += 11; g['page1_sync']()
        self.assertEqual(g['p1']['sent'], ['TX00', '6123', 'TM01']); self.assertFalse(tap._s['banned'])

    def test_bad_base_code_does_not_ban_bridge_code(self):
        self.white('TM01'); g = self.env({'TX00', '6123', 'TM01'}, ['TX00', '6123', 'OOPS'])
        for _ in range(10): self.t += 11; g['page1_sync']()
        self.assertNotIn('TM01', tap._s['banned'])
        g['BASE'].remove('OOPS')
        for _ in range(8): self.t += 11; g['page1_sync']()
        self.assertEqual(g['p1']['sent'], ['TX00', '6123', 'TM01'])

    def test_base_failure_keeps_original_behaviour(self):
        plain, hooked = self.env({'TX00'}, ['TX00', 'NEW'], SKELETON), None
        for _ in range(6): plain['page1_sync']()
        a = self.reqs; tap._config(); hooked = self.env({'TX00'}, ['TX00', 'NEW'])
        for _ in range(6): hooked['page1_sync']()
        self.assertEqual(a, self.reqs); self.assertEqual(plain['p1'], hooked['p1'])

    def test_base_changes_win(self):
        self.white('TM01'); g = self.env({'TX00', '6123', '7777', 'TM01'}, ['TX00', '6123']); g['page1_sync']()
        g['BASE'].append('7777'); g['page1_sync'](); self.assertEqual(g['p1']['sent'], ['TX00', '6123', '7777', 'TM01'])


class Verify(Base):
    REC = [dict(Date='20261228', Contract=c, **{'ContractMonth(Week)': m}, TradingSession=s, Open=o, High=h, Low=l, Last=x) for c, m, s, o, h, l, x in (
        ('TX', '202701', '一般', '38000', '38200', '37900', '38100'), ('MTX', '202701', '一般', '38001', '38200', '37899', '38100'),
        ('TMF', '202701', '一般', '38002', '38201', '37899', '38101'), ('TMF', '202701', '盤後', '37800', '38050', '37700', '38000'),
        ('TMF', '202702', '一般', '38050', '38250', '37950', '38150'), ('CCF', '202701', '一般', '82', '83', '81', '82.5'), ('CDF', '202701', '一般', '1', '1', '1', '1'))]

    def trial(self, o, h, l, x, hm='13:55', name='微台01'):
        ab.save_json(os.path.join(self.cfg['feed_dir'], 'trials.json'), {'TM01': dict(at=ts(hm), started_at=ts(hm) - 5, result='captured', quote=dict(quoted_at=ts(hm), name=name, open=o, high=h, low=l, last=x))})
        return ab.verify_code(self.cfg, 'TM01', lambda *a, **k: self.REC, lambda: at('20:00'))

    def test_micro_verified_then_approved(self):
        for q in ((38002.0, 38201.0, 37899.0, 38101.0), (37800.0, 38201.0, 37700.0, 38101.0)):       # 只有日盤／夜盤＋日盤
            e = self.trial(*q); self.assertEqual((e['product'], e['month'], e['approved']), ('TMF', '202701', False))
        w = ab.Whitelist(self.cfg['feed_dir']); self.assertIsNone(w.pick('micro_future', DAY, cal=Cal())[0])     # 比對成功但沒核准，一樣不能用
        ab.approve_code(self.cfg, 'TM01', '202701', '2027-01-20', Cal()); self.assertEqual(w.pick('micro_future', DAY, cal=Cal())[0]['code'], 'TM01')
        self.assertIsNone(w.pick('micro_future', date(2027, 1, 21), cal=Cal())[0])                              # 過了最後交易日

    def test_wrong_products(self):
        for q in ((38000.0, 38200.0, 37900.0, 38100.0), (38001.0, 38200.0, 37899.0, 38100.0), (1.0, 2.0, 3.0, 4.0), (1.0, 1.0, 1.0, 1.0)):
            with self.assertRaises(ab.ArenaError): self.trial(*q)                                    # 大台、小台、對不到、查不到股票
        with self.assertRaises(ab.ArenaError): self.trial(38002.0, 38201.0, 37899.0, 38101.0, hm='10:00')
        self.assertEqual(self.trial(82.0, 83.0, 81.0, 82.5)['stock'], '2303')
        self.assertEqual((ab.last_trading_day(2027, 1, Cal()), ab.last_trading_day(2027, 2, Cal())), (date(2027, 1, 20), date(2027, 2, 17)))


class Formal(Base):
    """缺行情、看不懂、沒保證金時，都不能產生正式結算。"""
    PLAN = ab.test_plan('gpt', 1, DAY).replace('現股當沖: 無', textwrap.dedent('''\
        現股當沖:
          - 代號: 2303 聯電
            方向: 多
            進場條件: 09:15 後 5 分 K 收在 99.5 以上
            停損: 98
            T1: 105
            T2: 110
            失效條件: 10:30 前沒觸發就取消
            理由: [x]'''))

    def run_(self, r, plan=None):
        cfg = dict(self.cfg, ais={'gpt': dict(mode='inbox')})
        w = types.SimpleNamespace(); f = Stocks(None); f.stock = lambda c: r | {'id': c}
        clock = lambda: at('13:55'); mk = ab.Market(cfg, Cal(), quiet, watch=w, fugle=f, clock=clock)
        with mock.patch.object(st, 'history', lambda repo, br, p, day, token='': [(at('08:10'), plan or self.PLAN)] if '_v1' in p else []):
            st.run_day(types.SimpleNamespace(cfg=cfg, market=mk, clock=clock, log=quiet, cal=Cal()), DAY)
        return ab.load_json(os.path.join(self.cfg['data_dir'], str(DAY), 'settle.json'), None)

    def test_ready_only_when_complete(self):
        full = raw(src=ts('13:30'), cover=list(range(int(ts('09:00')), int(ts('13:30')), 60)))
        lost = [t for t in full['cover'] if t != ts('11:00')]
        bad = self.run_(full | {'cover': lost})
        self.assertFalse(bad['ready']); self.assertIsNone(bad['result']['gpt']['accounts']); self.assertIn('中斷 1 分鐘', str(bad['result']['gpt']['not_ready']))
        gap = self.run_(full | {'cover': None, 'm1': [b for b in full['m1'] if b[0] != ts('11:00')]}); self.assertFalse(gap['ready'])
        self.assertFalse(self.run_(ab.blank('x', 'stock', '沒資料'))['ready'])
        ok = self.run_(full); self.assertTrue(ok['ready']); self.assertEqual(len(ok['result']['gpt']['trades']), 1)
        self.assertEqual(self.run_(ab.blank('x', 'stock', '來源後來壞了')), ok)                # 存下來的完整資料，重算結果相同

    def test_manual_not_ready(self):
        full = raw(src=ts('13:30'), cover=list(range(int(ts('09:00')), int(ts('13:30')), 60)))
        self.assertFalse(self.run_(full, self.PLAN.replace('收在 99.5 以上', '站穩 99.5'))['ready'])

    def test_versions(self):
        p = ab.test_plan
        h = [(at('08:10'), p('gpt', 1, DAY)), (at('08:20'), p('gpt', 1, DAY) + '#b'), (at('08:50'), p('gpt', 1, DAY) + '#late'), (at('09:25'), p('gpt', 2, DAY))]
        a, b = st.pick_versions(h[::-1]); self.assertEqual((a[0], b[0]), (at('08:20'), at('09:25')))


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
