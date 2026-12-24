# -*- coding: utf-8 -*-
"""練蠱比賽：行情橋接與自動交卷（獨立程式，只讀行情，沒有任何下單功能）。

    python arena_bridge.py probe              檢查四類行情（只印通過與否，不印價格）
    python arena_bridge.py snapshot           產生一份快照（只存本機）
    python arena_bridge.py submit-test        隔離測試：第一版、第二版提交與回讀
    python arena_bridge.py run                常駐：唯讀介面＋排程
    python arena_bridge.py settle [日期]      盤後結算草稿（只存本機）

設定檔 config.json（參考 config.example.json）；金鑰只從環境變數讀：
FUGLE_API_KEY、GEMINI_API_KEY、ARENA_GITHUB_TOKEN（付費的三家另有 OPENAI／META／ANTHROPIC_API_KEY）
"""
import base64, collections, hashlib, json, os, random, re, sys, threading, time
import urllib.error, urllib.parse, urllib.request
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TW = timezone(timedelta(hours=8))
AIS = {'claude': 'Claude', 'gpt': 'GPT', 'gemini': 'Gemini', 'muse': 'Muse'}
KEY_ENV = {'gemini': 'GEMINI_API_KEY', 'gpt': 'OPENAI_API_KEY', 'muse': 'META_API_KEY', 'claude': 'ANTHROPIC_API_KEY'}
SECRET_ENV = list(KEY_ENV.values()) + ['FUGLE_API_KEY', 'ARENA_GITHUB_TOKEN']
STALE = {'index_future': 120, 'micro_future': 120, 'stock_future': 300, 'stock': 180}
FEED_DEAD = 15                       # 旁路檔超過幾秒沒更新＝看盤程式或旁路停了
V1_OPEN, V1_END, V2_OPEN, V2_END = '08:00', '08:30', '09:21', '09:30'   # 09:21：等 09:15–09:20 那根 5 分 K 走完
SETTLE_AT = '13:50'
BANNED = {'2330', '2454', '2317', '2308', '3711'}      # 題目.md 第五節（2026-12-19 名單）


class ArenaError(Exception):
    pass


def now_tw():
    return datetime.now(TW)


def iso(ts):
    return None if ts is None else datetime.fromtimestamp(ts, TW).isoformat(timespec='seconds')


def redact(s):
    s = str(s)
    for k in SECRET_ENV:
        v = os.environ.get(k)
        if v and len(v) > 5:
            s = s.replace(v, '***')
    return re.sub(r'(?i)(bearer\s+|[?&](?:k|key|token|apikey)=)[^\s&"\']+', r'\1***', s)


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(path + '.tmp', path)


def load_json(path, default):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


class Log:
    """每行一筆 JSON，一天一檔；寫入前先遮掉金鑰。"""
    def __init__(self, folder, echo=True):
        self.folder, self.echo, self.lock = folder, echo, threading.Lock()

    def __call__(self, level, event, **kw):
        rec = {'t': now_tw().isoformat(timespec='seconds'), 'level': level, 'event': event, **kw}
        line = redact(json.dumps(rec, ensure_ascii=False, default=str))
        with self.lock:
            try:
                os.makedirs(self.folder, exist_ok=True)
                with open(os.path.join(self.folder, f'arena_{now_tw():%Y%m%d}.log'), 'a', encoding='utf-8') as f:
                    f.write(line + '\n')
            except OSError:
                pass
        if self.echo:
            print(line, file=sys.stderr if level == 'error' else sys.stdout)


# ---------------- 連線與重試 ----------------
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None                  # 不跟著轉址，避免把金鑰帶到別的網站


_opener = urllib.request.build_opener(_NoRedirect())
_local = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


class HttpError(ArenaError):
    def __init__(self, code, msg):
        super().__init__(f'HTTP {code} {msg}'); self.code = code


def http_json(url, headers=None, payload=None, method=None, timeout=20, tries=3, local=False, sleep=time.sleep):
    """網路錯誤、429、5xx 會重試（間隔加倍）；其他 4xx 立刻失敗。"""
    data = None if payload is None else json.dumps(payload).encode()
    h = {'Accept': 'application/json', 'User-Agent': 'arena-bridge', **(headers or {})}
    if data is not None:
        h['Content-Type'] = 'application/json'
    host = urllib.parse.urlsplit(url).netloc
    for i in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=h, method=method)
            with (_local if local else _opener).open(req, timeout=timeout) as r:
                return json.loads(r.read().decode('utf-8'))
        except urllib.error.HTTPError as e:
            err = HttpError(e.code, host)
            if e.code != 429 and e.code < 500:
                raise err from None
            wait = e.headers.get('Retry-After') if e.headers else None
        except (OSError, ValueError) as e:
            err, wait = ArenaError(redact(f'{host} {type(e).__name__}: {e}')), None
        if i + 1 < tries:
            sleep(min(30, float(wait)) if wait and wait.isdigit() else 2 ** i + random.random() / 2)
    raise err


# ---------------- 交易日 ----------------
class Calendar:
    """證交所休市日。查不到又沒有快取時回傳 None（不確定），排程一律當成不交卷。"""
    URL = 'https://www.twse.com.tw/rwd/zh/holidaySchedule/holidaySchedule?response=json'

    def __init__(self, cache, extra_closed=(), fetch=http_json, log=lambda *a, **k: None):
        self.cache, self.extra, self.fetch, self.log = cache, set(extra_closed), fetch, log
        self.tried = 0

    @staticmethod
    def parse(j):
        out, years = set(), set()
        for r in (j or {}).get('data') or []:
            m = re.search(r'(\d{3,4})\D+(\d{1,2})\D+(\d{1,2})', str(r[0]))
            if not m:
                continue
            y = int(m[1]); y += 1911 if y < 1000 else 0
            years.add(y)
            name = str(r[1]) if len(r) > 1 else ''
            if re.search(r'開始交易|最後交易', name):       # 這兩種是有開盤的日子
                continue
            out.add(date(y, int(m[2]), int(m[3])).isoformat())   # 「市場無交易，僅辦理結算交割」也是休市
        return {'years': sorted(years), 'closed': sorted(out)}

    def is_trading_day(self, d):
        if d.weekday() >= 5 or d.isoformat() in self.extra:
            return False
        c = load_json(self.cache, {})
        fresh = c.get('fetched') == now_tw().date().isoformat()
        if not fresh and time.time() - self.tried > 600:
            self.tried = time.time()
            try:
                p = self.parse(self.fetch(self.URL))
                if p['closed']:
                    c = dict(p, fetched=now_tw().date().isoformat()); save_json(self.cache, c)
            except ArenaError as e:
                self.log('warn', 'calendar_fetch_failed', error=str(e))
        if d.year not in (c.get('years') or []):
            return None
        return d.isoformat() not in c['closed']


def in_session(kind, now, trading):
    """trading(date) -> True/False/None。None（不確定）當成非交易時段。"""
    hm = now.strftime('%H:%M:%S')
    if kind == 'stock':
        return '09:00:00' <= hm < '13:30:00' and trading(now.date()) is True
    if '08:45:00' <= hm < '13:45:00':
        return trading(now.date()) is True
    if kind != 'stock_future':
        if hm >= '15:00:00':
            return trading(now.date()) is True
        if hm < '05:00:00':
            return trading(now.date() - timedelta(days=1)) is True
    return False


# ---------------- K 棒 ----------------
def bars5(m1, now_ts):
    """1 分 K（開始時間）→ 5 分 K。只給已經走完的 5 分鐘。"""
    out = {}
    for t, o, h, l, c, v in sorted(m1):
        k = int(t) // 300 * 300
        if k + 300 > now_ts:
            continue
        b = out.get(k)
        if b is None:
            out[k] = [k, o, h, l, c, v]
        else:
            b[2] = max(b[2], h); b[3] = min(b[3], l); b[4] = c; b[5] += v
    return [out[k] for k in sorted(out)]


def show_bars(rows, mins):
    return [dict(start=iso(b[0]), end=iso(b[0] + mins * 60), open=b[1], high=b[2], low=b[3], close=b[4], volume=b[5])
            for b in rows]


def num(x):
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and x == x and x > 0 else None


def blank(id_, kind, reason, source=None):
    return dict(id=id_, kind=kind, name='', source=source, last=None, ref=None, open=None, high=None, low=None,
                bid=None, ask=None, volume=None, source_ts=None, received_ts=None, m1=[], error=reason)


# ---------------- 行情來源 ----------------
class WatchTx:
    """大台：讀本機看盤程式的 GET 介面。永遠不送 POST。"""
    def __init__(self, base, fetch=http_json):
        host = urllib.parse.urlsplit(base).hostname
        if host not in ('127.0.0.1', 'localhost', '::1'):
            raise ArenaError('watch_url 只能是本機位址')
        self.base, self.fetch = base.rstrip('/'), fetch

    def tx(self, full=False):
        d = self.fetch(self.base + '/data', local=True, timeout=5)
        k = self.fetch(self.base + '/ta/data?k=TX00' + ('' if full else '&tail=1'), local=True, timeout=15)
        got = time.time()
        q = (d.get('q') or {}).get('TX00') or {}
        name = q.get('name') or ''
        if '假資料' in name:
            return blank('TX', 'index_future', '看盤程式在假資料模式', 'capital')
        m1 = [b for b in k.get('m1') or [] if len(b) >= 6]
        ts = None
        if m1:
            ts = m1[-1][0]                                  # 沒有秒數時用最後一根 K 棒的開始時間（保守）
            tick = (d.get('ticks') or [[None]])[0][0]
            if tick:
                day = datetime.fromtimestamp(ts, TW)
                h, m, s = map(int, tick.split(':'))
                t = day.replace(hour=h, minute=m, second=s).timestamp()
                if abs(t - ts) <= 120:
                    ts = t
        r = blank('TX', 'index_future', None, 'capital')
        r.update(name=name or '台指近', source_ts=ts, received_ts=got, m1=m1, volume=q.get('vol'),
                 **{f: num(q.get(f)) for f in ('last', 'ref', 'open', 'high', 'low', 'bid', 'ask')})
        if not r['last']:
            r['error'] = '看盤程式沒有大台價格'
        return r

    def overseas(self):
        f = self.fetch(self.base + '/market/data', local=True, timeout=10).get('foreign') or {}
        return [dict(symbol=s, name=v.get('name'), last=v.get('last'), ref=v.get('ref'), source=v.get('src'),
                     source_time=iso(v['t']) if num(v.get('t')) else None) for s, v in f.items()]


class CapitalTap:
    """微台、個股期：讀 arena_tap.py 寫的檔案（群益第 1 頁報價）。"""
    def __init__(self, folder):
        self.folder = folder

    def load(self, full=False):
        for _ in range(5):                                        # Windows 上剛好碰到對方在換檔會讀取失敗，重讀即可
            j = load_json(os.path.join(self.folder, 'full.json' if full else 'quotes.json'), None)
            if j:
                break
            time.sleep(0.05)
        if not j:
            raise ArenaError('沒有群益旁路檔（arena_tap 還沒安裝或沒開看盤程式）')
        age = time.time() - (j.get('written_at') or 0)
        if not full and age > FEED_DEAD:
            raise ArenaError(f'群益旁路檔已 {int(age)} 秒沒更新')
        return j

    def _one(self, j, code, id_, kind):
        q = (j.get('quotes') or {}).get(code)
        if not q:
            return blank(id_, kind, f'群益沒有 {code} 的報價', 'capital_tap')
        r = blank(id_, kind, None, 'capital_tap')
        r.update(name=q.get('name') or '', source_ts=q.get('trade_at'), received_ts=q.get('received_at'),
                 m1=q.get('bars') or [], volume=q.get('volume'),
                 **{f: num(q.get(f)) for f in ('last', 'ref', 'open', 'high', 'low', 'bid', 'ask')})
        return r

    def micro(self, j):
        """微台一定要是名稱含「微」的獨立商品；不符合就回無資料，絕不改用大台。"""
        code = j.get('micro')
        if not code:
            return blank('TMF', 'micro_future', '群益微台代碼還沒確認。' + (j.get('err') or ''), 'capital_tap')
        r = self._one(j, code, 'TMF', 'micro_future')
        tx = (j.get('quotes') or {}).get('TX00') or {}
        if not r['error']:
            if code.startswith(('TX', 'MTX')) or '微' not in r['name']:
                return blank('TMF', 'micro_future', f'{code} 的名稱不是微台，拒絕使用', 'capital_tap')
            same = ('last', 'open', 'high', 'low', 'volume')
            if tx and r['volume'] and all(r[f] == tx.get(f) for f in same):
                return blank('TMF', 'micro_future', '微台資料和大台完全相同，疑似代碼對應錯誤，拒絕使用', 'capital_tap')
        return r

    def stock_future(self, j, code, stock):
        return self._one(j, code, code, 'stock_future') | {'underlying': stock}


class Fugle:
    """現股：富果免費方案（每分鐘 60 次，這裡最多用 50 次）。"""
    BASE = 'https://api.fugle.tw/marketdata/v1.0/stock/intraday/'

    def __init__(self, fetch=http_json, rpm=50, sleep=time.sleep):
        self.fetch, self.rpm, self.sleep = fetch, rpm, sleep
        self.calls, self.lock = collections.deque(), threading.Lock()

    def _get(self, path):
        key = os.environ.get('FUGLE_API_KEY', '').strip()
        if not key:
            raise ArenaError('沒有設定 FUGLE_API_KEY')
        with self.lock:
            while len(self.calls) >= self.rpm and time.time() - self.calls[0] < 60:
                self.sleep(max(0.05, 60 - (time.time() - self.calls[0])))
            if len(self.calls) >= self.rpm:
                self.calls.popleft()
            self.calls.append(time.time())
        return self.fetch(self.BASE + path, headers={'X-API-KEY': key})

    def stock(self, code):
        if not re.fullmatch(r'\d{4,6}[A-Z]?', code):
            return blank(code, 'stock', '股票代號格式不對', 'fugle')
        q = self._get('quote/' + code)
        c = self._get(f'candles/{code}?timeframe=1')
        got = time.time()
        if q.get('symbol') != code or c.get('symbol') != code:
            return blank(code, 'stock', '回傳的股票代號不符', 'fugle')
        m1 = sorted([int(datetime.fromisoformat(b['date']).timestamp()), b['open'], b['high'], b['low'], b['close'], b['volume']]
                    for b in c.get('data') or [])
        bid, ask = (q.get('bids') or [{}])[0], (q.get('asks') or [{}])[0]
        ts = q.get('lastUpdated')
        r = blank(code, 'stock', None, 'fugle')
        r.update(name=q.get('name') or '', last=num(q.get('lastPrice')), ref=num(q.get('previousClose')),
                 open=num(q.get('openPrice')), high=num(q.get('highPrice')), low=num(q.get('lowPrice')),
                 bid=num(bid.get('price')), ask=num(ask.get('price')), volume=(q.get('total') or {}).get('tradeVolume'),
                 source_ts=ts / 1e6 if num(ts) else None, received_ts=got, m1=m1)
        if not r['last']:
            r['error'] = '沒有成交價'
        return r


# ---------------- 快照（四家共用） ----------------
def finish(raw, now, trading):
    """原始行情 → 對外格式；時效在這裡統一判斷。"""
    ts = now.timestamp()
    r = {k: v for k, v in raw.items() if k not in ('m1', 'source_ts', 'received_ts')}
    src = raw.get('source_ts')
    age = None if src is None else round(ts - src, 1)
    if raw['error']:
        st = 'unavailable'
    elif not in_session(raw['kind'], now, trading):
        st = 'closed'
    elif age is None or age > STALE[raw['kind']]:
        st = 'stale'
    elif age < -60:
        st = 'stale'; r['error'] = '行情時間比電腦時間還晚，請檢查電腦時鐘'
    else:
        st = 'fresh'
    today = [b for b in raw['m1'] if b[0] >= raw['m1'][-1][0] - 20 * 3600]
    done = [b for b in today if b[0] + 60 <= ts]
    r['first_bar'] = iso(today[0][0]) if today else None
    r.update(status=st, usable=st == 'fresh', source_time=iso(src), received_time=iso(raw.get('received_ts')), age_seconds=age,
             bars_1m=show_bars(done[-45:], 1), bars_5m=show_bars(bars5(today, ts)[-60:], 5))
    return r


def digest(obj):
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


class Market:
    def __init__(self, cfg, calendar, log, watch=None, tap=None, fugle=None, clock=now_tw):
        self.cfg, self.cal, self.log, self.clock = cfg, calendar, log, clock
        self.watch = watch or WatchTx(cfg['watch_url'])
        self.tap = tap or CapitalTap(cfg['feed_dir'])
        self.fugle = fugle or Fugle()
        self.lock, self.last = threading.RLock(), None

    def _try(self, id_, kind, fn):
        try:
            r = fn()
        except Exception as e:                    # 一個商品壞掉不能拖垮整份快照
            r = blank(id_, kind, redact(e)[:160])
        if r['error']:
            self.log('warn', 'quote_unavailable', id=id_, reason=r['error'])
        return r

    def fut_code(self, stock):
        fc = ((load_json(self.cfg['sf_list'], {}).get('codes') or {}).get(stock) or {}).get('fc')
        return fc + 'F00' if fc else None

    def request_futures(self, stocks):
        """告訴旁路要加訂哪些股期（代碼只從期交所清單來）。"""
        codes = sorted({c for c in map(self.fut_code, stocks) if c})[:20]
        save_json(os.path.join(self.cfg['feed_dir'], 'want.json'), {'codes': codes})
        return codes

    def futures(self, stocks):
        try:
            j, why = self.tap.load(), None
        except ArenaError as e:
            j, why = {}, str(e)
        out = [self._try('TMF', 'micro_future', lambda: blank('TMF', 'micro_future', why) if why else self.tap.micro(j))]
        for s in stocks:
            code = self.fut_code(s)
            out.append(self._try(code or s + '期', 'stock_future', lambda: blank(
                code or s + '期', 'stock_future', why or '期交所清單查不到這檔股期') if why or not code
                else self.tap.stock_future(j, code, s)))
        return out

    def build(self):
        """抓一次、凍結、編號。四家拿到的是同一個檔案的內容。"""
        with self.lock:
            now = self.clock()
            raws = [self._try('TX', 'index_future', self.watch.tx)] + self.futures(self.cfg['futures'])
            raws += [self._try(c, 'stock', lambda c=c: self.fugle.stock(c)) for c in self.cfg['stocks']]
            try:
                overseas = self.watch.overseas()
            except Exception as e:
                overseas = []; self.log('warn', 'overseas_unavailable', reason=redact(e)[:160])
            now = self.clock()
            body = dict(schema=1, as_of=now.isoformat(timespec='seconds'), timezone='Asia/Taipei',
                        trading_day=self.cal.is_trading_day(now.date()),
                        bar_time='start 含、end 不含；只有已經走完的 K 棒',
                        rule='usable=false 的行情不可當成即時價；TMF 是微台，TX 是大台，不可互相代替；ref 是 source_time 那一天的前一日收盤，盤前看到的 last 是上一個交易日的收盤',
                        quotes=[finish(r, now, self.cal.is_trading_day) for r in raws], overseas=overseas)
            h = digest(body)
            snap = dict(snapshot_id=f'{now:%Y%m%dT%H%M%S}-{h[:8]}', sha256=h, **body)
            save_json(os.path.join(self.cfg['data_dir'], f'{now:%Y-%m-%d}', 'snapshots', snap['snapshot_id'] + '.json'), snap)
            self.last = snap
            self.log('info', 'snapshot', id=snap['snapshot_id'], status={q['id']: q['status'] for q in snap['quotes']})
            return snap

    def latest(self, max_age=30):
        with self.lock:                                           # 同時來讀的人排隊，後到的拿同一份
            s = self.last
            if s and (self.clock() - datetime.fromisoformat(s['as_of'])).total_seconds() <= max_age:
                return s
            return self.build()

    def extra(self, plan):
        """某一家自己選的、共用名單沒有的股票。只給那一家，避免洩漏別人的選股。"""
        items = parse_plan(plan)
        st = [c for c in codes_in(items['現股當沖']) if c not in self.cfg['stocks']][:10]
        fu = [c for c in codes_in(items['個股期']) if c not in self.cfg['futures']][:6]
        now = self.clock()
        raws = [self._try(c, 'stock', lambda c=c: self.fugle.stock(c)) for c in st]
        raws += [r for r in (self.futures(fu)[1:] if fu else [])]
        return [finish(r, now, self.cal.is_trading_day) for r in raws]


# ---------------- 作業格式 ----------------
SECTIONS = ('台指期規則', '個股期', '現股當沖')
FIELDS = ('條件', '動作', '停損', '出場', '失效條件', '理由', '代號', '規格', '方向', '進場條件', 'T1', 'T2')


def head(text, name):
    m = re.search(rf'^\s*{name}\s*[:：]\s*(.*)$', text, re.M)
    return m[1].strip() if m else None


def parse_plan(text):
    out = {s: [] for s in SECTIONS}
    sec = item = key = None
    for raw in text.splitlines():
        line = re.sub(r'\s+#.*$', '', raw).strip()
        m = re.match(r'^(\S+?)\s*[:：]', raw)
        if m and not raw.startswith((' ', '-', '\t')):
            sec = m[1] if m[1] in SECTIONS else None
            item = key = None
            continue
        if not sec or not line:
            continue
        m = re.match(r'^(-\s*)?(' + '|'.join(FIELDS) + r')\s*[:：]\s*(.*)$', line)
        if m:
            if m[1] or item is None:
                item = {}; out[sec].append(item)
            key = m[2]; item[key] = m[3].strip()
        elif item is not None and key:
            item[key] += ' ' + line
    return out


def codes_in(items):
    return list(dict.fromkeys(m[0] for i in items for m in [re.match(r'\d{4,6}', i.get('代號', ''))] if m))


def side_of(s):
    s = s or ''
    return 1 if '多' in s and '空' not in s else -1 if '空' in s and '多' not in s else 0


def clean_reply(text):
    m = re.search(r'```\w*\n(.*?)```', text or '', re.S)
    return ((m[1] if m else text or '').strip() + '\n')


def validate_plan(text, ai, version, day):
    """回傳不合格的原因；空的才可以交。"""
    e = []
    v = head(text, '版本') or ''
    if not (('一' in v or '1' in v) if version == 1 else ('二' in v or '2' in v)):
        e.append(f'版本要寫第{"一" if version == 1 else "二"}版')
    d = re.findall(r'(\d{4})\D(\d{1,2})\D(\d{1,2})', head(text, '日期') or '')
    if not any(tuple(map(int, x)) == (day.year, day.month, day.day) for x in d):
        e.append('日期不是今天')
    if AIS[ai].lower() not in (head(text, 'AI') or '').lower():
        e.append('AI 名稱不符')
    if version == 2 and not re.match(r'\s*修改紀錄\s*[:：]', text):
        e.append('第二版最上面要寫修改紀錄')
    for n in ('大盤看法', '信心', '昨收資料', '參考昨天'):
        if head(text, n) is None:
            e.append(f'缺少「{n}」')
    for s in SECTIONS:
        if not re.search(rf'^{s}\s*[:：]', text, re.M):
            e.append(f'缺少「{s}」')
    p = parse_plan(text)
    need = {'台指期規則': ('條件', '動作', '停損', '出場', '失效條件', '理由')}
    for s in SECTIONS:
        for i, it in enumerate(p[s], 1):
            miss = [f for f in need.get(s, ('代號', '方向', '進場條件', '停損', 'T1', 'T2', '失效條件', '理由')) if not it.get(f)]
            if miss:
                e.append(f'{s}第 {i} 筆缺少：{"、".join(miss)}')
        if s == '台指期規則':
            continue
        for sg, nm in ((1, '多'), (-1, '空')):
            if sum(side_of(i.get('方向')) == sg for i in p[s]) > (3 if s == '個股期' else 5):
                e.append(f'{s}{nm}方超過檔數上限')
        if any(side_of(i.get('方向')) == 0 for i in p[s]):
            e.append(f'{s}有方向看不懂')
        bad = [c for c in codes_in(p[s]) if c in BANNED]
        if bad:
            e.append(f'{s}有禁止交易的股票：{"、".join(bad)}')
    return e


# ---------------- 交卷（GitHub Contents API） ----------------
class Submitter:
    """第一版只能新建；第二版只能蓋掉「我們自己交、而且沒有人改過」的第一版。每次都回讀核對。"""
    API = 'https://api.github.com/repos/'

    def __init__(self, cfg, log, clock=now_tw, call=None, token=None):
        g = cfg['github']
        if not re.fullmatch(r'[\w.-]+/[\w.-]+', g['repo']):
            raise ArenaError('repo 格式不對')
        self.repo, self.branch, self.mode = g['repo'], g['branch'], g.get('mode', 'test')
        self.receipts = os.path.join(cfg['data_dir'], 'receipts_%s.json' % self.mode)
        self.log, self.clock, self.token = log, clock, token
        self.call = call or self._call
        if self.mode not in ('test', 'live'):
            raise ArenaError('github.mode 只能是 test 或 live')
        if self.mode == 'live' and os.environ.get('ARENA_LIVE') != 'YES':
            raise ArenaError('正式模式要另外設定環境變數 ARENA_LIVE=YES')

    def _call(self, method, path, payload=None):
        tok = self.token or os.environ.get('ARENA_GITHUB_TOKEN', '').strip()
        if not tok:
            raise ArenaError('沒有設定 ARENA_GITHUB_TOKEN')
        url = f'{self.API}{self.repo}/contents/{urllib.parse.quote(path)}'
        if method == 'GET':
            url += '?ref=' + urllib.parse.quote(self.branch, safe='')
        return http_json(url, {'Authorization': 'Bearer ' + tok, 'X-GitHub-Api-Version': '2022-11-28'},
                         payload, method, timeout=25, tries=3 if method == 'GET' else 1)   # PUT 不盲目重送，由下面回讀決定

    def path(self, ai, day, run=''):
        if ai not in AIS:
            raise ArenaError('不認得的參賽者')
        if self.mode == 'test':
            return f'test/arena-bridge/{day.isoformat()}{"-" + run if run else ""}/{ai}.md'
        if day != self.clock().date():
            raise ArenaError('正式模式只能交今天的作業，不能動歷史檔案')
        return f'{day.isoformat()}/{ai}.md'

    def read(self, path):
        try:
            d = self.call('GET', path)
        except HttpError as e:
            if e.code == 404:
                return None, None
            raise
        return base64.b64decode(d['content']).decode('utf-8'), d['sha']

    def submit(self, ai, version, text, day, run='', tries=3):
        path = self.path(ai, day, run)
        rec = load_json(self.receipts, {})
        old = rec.get(path) or {}
        for i in range(tries):
            cur, sha = self.read(path)
            if cur == text:                                   # 上一次其實有寫進去，只是回應沒收到
                return self._done(rec, path, version, sha, old.get('commit') if i == 0 else 'confirmed-by-readback', text)
            if version == 1 and cur is not None:
                raise ArenaError(f'{path} 已經有作業，不覆蓋')
            if version == 2 and cur is not None and sha != old.get('sha'):
                raise ArenaError(f'{path} 不是本程式交的版本，或已被別人修改，不覆蓋')
            body = {'message': f'{"[測試] " if self.mode == "test" else ""}{AIS[ai]} 第{"一" if version == 1 else "二"}版：{path}',
                    'content': base64.b64encode(text.encode()).decode(), 'branch': self.branch}
            if sha:
                body['sha'] = sha
            commit = None
            try:
                commit = self.call('PUT', path, body)['commit']['sha']
            except HttpError as e:
                if e.code not in (409, 422, 429) and e.code < 500:
                    raise
                self.log('warn', 'submit_retry', path=path, error=str(e))
            except ArenaError as e:
                self.log('warn', 'submit_retry', path=path, error=str(e))
            back, bsha = self.read(path)
            if back == text:
                return self._done(rec, path, version, bsha, commit or 'confirmed-by-readback', text)
            if i + 1 < tries:
                time.sleep(2 ** i)
        raise ArenaError(f'{path} 提交後回讀不一致')

    def _done(self, rec, path, version, sha, commit, text):
        r = dict(path=path, version=version, sha=sha, commit=commit, verified=True,
                 text_sha256=hashlib.sha256(text.encode()).hexdigest(), at=self.clock().isoformat(timespec='seconds'))
        rec[path] = r; save_json(self.receipts, rec)
        hist = os.path.join(os.path.dirname(self.receipts), 'submissions.jsonl')
        with open(hist, 'a', encoding='utf-8') as f:
            f.write(json.dumps(dict(r, mode=self.mode), ensure_ascii=False) + '\n')
        self.log('info', 'submitted', **r)
        return r


# ---------------- 四家 AI ----------------
def ask_ai(ai, cfg, prompt, fetch=http_json):
    c = cfg['ais'][ai]
    if ai != 'gemini' and not c.get('allow_paid'):
        raise ArenaError(f'{AIS[ai]} 要付費 API，主辦人還沒同意（allow_paid=false）')
    key = os.environ.get(KEY_ENV[ai], '').strip()
    if not key:
        raise ArenaError(f'沒有設定 {KEY_ENV[ai]}')
    m, msg = c['model'], [{'role': 'user', 'content': prompt}]
    if ai == 'gemini':
        d = fetch(f'https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent', {'x-goog-api-key': key},
                  {'contents': [{'parts': [{'text': prompt}]}], 'generationConfig': {'maxOutputTokens': 8192}}, timeout=120)
        return ''.join(p.get('text', '') for p in d['candidates'][0]['content']['parts'] if not p.get('thought'))
    if ai == 'gpt':
        d = fetch('https://api.openai.com/v1/responses', {'Authorization': 'Bearer ' + key},
                  {'model': m, 'input': prompt, 'max_output_tokens': 8192, 'store': False}, timeout=120)
        return ''.join(x.get('text', '') for o in d['output'] if o.get('type') == 'message'
                       for x in o.get('content', []) if x.get('type') == 'output_text')
    if ai == 'muse':
        d = fetch('https://api.meta.ai/v1/chat/completions', {'Authorization': 'Bearer ' + key},
                  {'model': m, 'messages': msg, 'max_completion_tokens': 8192}, timeout=120)
        return d['choices'][0]['message']['content']
    d = fetch('https://api.anthropic.com/v1/messages', {'x-api-key': key, 'anthropic-version': '2023-06-01'},
              {'model': m, 'max_tokens': 8192, 'messages': msg}, timeout=120)
    return ''.join(p.get('text', '') for p in d['content'] if p.get('type') == 'text')


def make_prompt(ai, version, day, rules, snap, own='', extra=(), review=''):
    s = [rules, f'\n---\n你是 {AIS[ai]}，今天是 {day.isoformat()}。請寫第{"一" if version == 1 else "二"}版，只輸出作業本文，不要加說明。',
         '行情只能用下面的快照，不可以自己編；status 不是 fresh 就不能當成即時價，查不到的寫「待確認」。'
         '微台只能看 TMF；TMF 沒資料時寫待確認，不可以用 TX 代替。昨收資料要寫快照編號和時間。',
         f'共用行情快照（四家相同）：\n{json.dumps(snap, ensure_ascii=False)}']
    if extra:
        s.append('你自己第一版選股的行情（只有你看得到）：\n' + json.dumps(list(extra), ensure_ascii=False))
    if own:
        s.append('你的第一版：\n' + own)
    if version == 2:
        s.append('第二版最上面先寫「修改紀錄:」，每筆一行。已經觸發的單不能改。')
    if review:
        s.append('前一個交易日的成績與檢討：\n' + review)
    return '\n\n'.join(s)


# ---------------- 排程 ----------------
class Runner:
    def __init__(self, cfg, log, market=None, sub=None, clock=now_tw, ask=ask_ai):
        self.cfg, self.log, self.clock, self.ask = cfg, log, clock, ask
        self.cal = market.cal if market else Calendar(os.path.join(cfg['data_dir'], 'holidays.json'), cfg.get('extra_closed', ()), log=log)
        self.market = market or Market(cfg, self.cal, log, clock=clock)
        self.sub = sub or Submitter(cfg, log, clock=clock)
        self.state_path = os.path.join(cfg['data_dir'], 'state_%s.json' % self.sub.mode)
        self.next_try, self.said = {}, set()

    def dir(self, day, *p):
        return os.path.join(self.cfg['data_dir'], day.isoformat(), *p)

    def once(self, key, level, event, **kw):
        if key not in self.said:
            self.said.add(key); self.log(level, event, **kw)

    def rules(self):
        with open(self.cfg['rules_file'], encoding='utf-8') as f:
            return f.read()

    def frozen(self, version, day):
        """同一天同一版只有一份快照；重開程式也沿用，四家才會一致。"""
        p = self.dir(day, f'v{version}_snapshot.json')
        s = load_json(p, None)
        if not s:
            s = self.market.build(); save_json(p, s)
        return s

    def job(self, ai, version, day):
        base = self.dir(day, f'{ai}_v{version}')
        own = ''
        if version == 2:
            try:
                with open(self.dir(day, f'{ai}_v1.md'), encoding='utf-8') as f:
                    own = f.read()
            except OSError:
                pass
        snap = self.frozen(version, day)
        if version == 2 and not any(q['usable'] for q in snap['quotes']):
            try:
                os.remove(self.dir(day, 'v2_snapshot.json'))      # 全部過期：可能臨時休市或斷線，下次重抓
            except OSError:
                pass
            raise ArenaError('開盤後沒有任何一筆即時行情（臨時休市或斷線），不交第二版')
        if not os.path.exists(base + '_prompt.md'):
            prompt = make_prompt(ai, version, day, self.rules(), snap, own, self.market.extra(own) if own else ())
            os.makedirs(self.dir(day), exist_ok=True)
            with open(base + '_prompt.md', 'w', encoding='utf-8') as f:
                f.write(prompt)
        with open(base + '_prompt.md', encoding='utf-8') as f:
            prompt = f.read()
        if self.cfg['ais'][ai]['mode'] == 'api':
            if os.path.exists(base + '.md'):                      # 已經產生過、只差交出去：不重問、不換答案
                with open(base + '.md', encoding='utf-8') as f:
                    text = f.read()
            else:
                text = clean_reply(self.ask(ai, self.cfg, prompt))
        else:
            box = os.path.join(self.cfg['inbox_dir'], day.isoformat(), f'{ai}_v{version}.md')
            if not os.path.exists(box):
                return None                                       # 還沒貼上來
            with open(box, encoding='utf-8-sig') as f:
                text = clean_reply(f.read())
        bad = validate_plan(text, ai, version, day)
        if bad:
            with open(base + '_rejected.md', 'w', encoding='utf-8') as f:
                f.write(text)
            raise ArenaError('作業格式不合格：' + '；'.join(bad))
        if self.sub.mode == 'live' and self.clock().strftime('%H:%M') >= (V1_END if version == 1 else V2_END):
            raise ArenaError('產生完已經過截止時間，不交')
        with open(base + '.md', 'w', encoding='utf-8') as f:
            f.write(text)
        return self.sub.submit(ai, version, text, day)

    def tick(self):
        now = self.clock(); day, hm = now.date(), now.strftime('%H:%M')
        td = self.cal.is_trading_day(day)
        if td is not True:
            self.once((day, td), 'info' if td is False else 'error', 'market_closed' if td is False else 'calendar_unknown', day=day.isoformat())
            return
        st = load_json(self.state_path, {})
        done = st.setdefault(day.isoformat(), {})
        ver = 1 if V1_OPEN <= hm < V1_END else 2 if V2_OPEN <= hm < V2_END else 0
        for ai in (self.cfg['ais'] if ver else ()):
            k = f'{ai}_v{ver}'
            if self.cfg['ais'][ai]['mode'] == 'off' or k in done or time.time() < self.next_try.get(k, 0):
                continue
            try:
                r = self.job(ai, ver, day)
                if r:
                    done[k] = r; save_json(self.state_path, st)
                    if ver == 1:
                        self.want_futures(day)
            except Exception as e:                                # 一家失敗不影響其他家
                self.next_try[k] = time.time() + 45
                self.log('error', 'job_failed', job=k, error=redact(e)[:300])
        for v, end in ((1, V1_END), (2, V2_END)):
            if hm >= end:
                for ai, c in self.cfg['ais'].items():
                    if c['mode'] != 'off' and f'{ai}_v{v}' not in done:
                        self.once((day, ai, v), 'error', 'deadline_missed', job=f'{ai}_v{v}')
        if hm >= SETTLE_AT and 'settle' not in done and time.time() >= self.next_try.get('settle', 0):
            try:
                import arena_settle
                done['settle'] = arena_settle.run_day(self, day); save_json(self.state_path, st)
            except Exception as e:
                self.next_try['settle'] = time.time() + 300
                self.log('error', 'settle_failed', error=redact(e)[:300])

    def want_futures(self, day):
        stocks = list(self.cfg['futures'])
        for ai in self.cfg['ais']:
            try:
                with open(self.dir(day, f'{ai}_v1.md'), encoding='utf-8') as f:
                    stocks += codes_in(parse_plan(f.read())['個股期'])
            except OSError:
                pass
        self.market.request_futures(stocks)


# ---------------- 唯讀介面（只給本機） ----------------
def make_server(market, port):
    class H(BaseHTTPRequestHandler):
        def _send(self, code, obj):
            b = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json; charset=utf-8'); self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)

        def do_GET(self):
            host = (self.headers.get('Host') or '').rsplit(':', 1)[0]
            if host not in ('127.0.0.1', 'localhost'):            # 擋掉用別的網域名稱繞進來的網頁
                return self._send(403, {'error': 'local only'})
            p = urllib.parse.urlsplit(self.path).path
            try:
                if p == '/health':
                    s = market.last
                    return self._send(200, {'ok': True, 'read_only': True, 'last_snapshot': s and s['snapshot_id'],
                                            'status': {q['id']: q['status'] for q in s['quotes']} if s else {}})
                if p == '/v1/snapshot':
                    return self._send(200, market.latest())
                m = re.fullmatch(r'/v1/snapshot/((\d{4})(\d\d)(\d\d)T\d{6}-[0-9a-f]{8})', p)
                if m:
                    s = load_json(os.path.join(market.cfg['data_dir'], f'{m[2]}-{m[3]}-{m[4]}', 'snapshots', m[1] + '.json'), None)
                    return self._send(200, s) if s else self._send(404, {'error': 'not found'})
                self._send(404, {'error': 'not found'})
            except Exception as e:
                market.log('error', 'api_error', error=redact(e)[:200]); self._send(500, {'error': 'internal'})

        def _no(self):
            self.close_connection = True
            self._send(405, {'error': 'read only'})
        do_POST = do_PUT = do_DELETE = do_PATCH = _no

        def log_message(self, *a):
            pass
    return ThreadingHTTPServer(('127.0.0.1', port), H)            # 寫死只聽本機


# ---------------- 指令 ----------------
def load_config(path=None):
    path = path or os.path.join(HERE, 'config.json')
    with open(path, encoding='utf-8-sig') as f:
        cfg = json.load(f)
    root = os.path.dirname(os.path.abspath(path))
    for k in ('data_dir', 'inbox_dir', 'feed_dir', 'sf_list', 'rules_file'):
        cfg[k] = os.path.normpath(os.path.join(root, cfg[k]))
    if set(cfg['ais']) - set(AIS) or any(c['mode'] not in ('api', 'inbox', 'off') for c in cfg['ais'].values()):
        raise ArenaError('ais 設定不對')
    if len(cfg['stocks']) > 12:
        raise ArenaError('共用現股最多 12 檔（富果免費額度）')
    return cfg


def probe(market):
    s = market.build(); ok = True
    print(f'交易日：{s["trading_day"]}　時間：{s["as_of"]}')
    for q in s['quotes']:
        good = q['status'] in ('fresh', 'closed') and q['last'] is not None and bool(q['bars_1m'])
        ok &= good
        print(f'{"通過" if good else "未過"}　{q["kind"]:<13}{q["id"]:<8}狀態={q["status"]}　來源={q["source"]}　'
              f'行情時間={q["source_time"]}　1分K={len(q["bars_1m"])}　5分K={len(q["bars_5m"])}　第一根={(q["first_bar"] or "-")[11:16]}　{q["error"] or ""}')
    print('核對：流動性好的現股，第一根 1 分 K 應該是 09:00；如果是 09:01，代表來源標的是結束時間，請先不要上線')
    print('盤中即時性：' + ('全部通過' if all(q['usable'] for q in s['quotes']) else '還沒全部通過（要在 09:05～13:20 執行才算數）'))
    return ok


def test_plan(ai, version, day):
    t = (f'版本: 第{"一" if version == 1 else "二"}版\n日期: {day.isoformat()}\nAI: {AIS[ai]}\n大盤看法: 盤整\n信心: 1\n'
         '昨收資料: 隔離測試，不是交易計畫，不計分\n參考昨天: 無\n台指期規則: 無\n個股期: 無\n現股當沖: 無\n')
    return ('修改紀錄:\n- 隔離測試 / 保留 / 驗證第二版覆蓋\n' if version == 2 else '') + t


def submit_test(cfg, log, sub=None):
    cfg = dict(cfg, github=dict(cfg['github'], mode='test'))      # 不論設定檔怎麼寫，這個指令只寫測試路徑
    sub = sub or Submitter(cfg, log)
    day, run, out = sub.clock().date(), f'{sub.clock():%H%M%S}', []
    for ai in AIS:
        for v in (1, 2):
            t = test_plan(ai, v, day)
            bad = validate_plan(t, ai, v, day)
            if bad:
                raise ArenaError(str(bad))
            out.append(sub.submit(ai, v, t, day, run))
    return out


def main(argv):
    for s in (sys.stdout, sys.stderr):
        if hasattr(s, 'reconfigure'):
            s.reconfigure(errors='replace')                       # Windows 主控台印不出的字不要讓程式停掉
    cmd = argv[0] if argv else ''
    if cmd not in ('probe', 'snapshot', 'submit-test', 'run', 'settle'):
        print(__doc__); return 2
    cfg = load_config(os.environ.get('ARENA_CONFIG'))
    log = Log(os.path.join(cfg['data_dir'], 'logs'))
    if cmd == 'submit-test':
        r = submit_test(cfg, log)
        print(f'通過：{len(r)} 次提交都回讀一致'); return 0
    r = Runner(cfg, log)
    if cmd == 'probe':
        r.market.request_futures(cfg['futures'])
        return 0 if probe(r.market) else 1
    if cmd == 'snapshot':
        print(r.market.build()['snapshot_id']); return 0
    if cmd == 'settle':
        import arena_settle
        print(arena_settle.run_day(r, date.fromisoformat(argv[1]) if len(argv) > 1 else now_tw().date())); return 0
    r.market.request_futures(cfg['futures'])
    srv = make_server(r.market, cfg['port'])                      # Port 已被占用會直接失敗＝不會重複執行
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    log('info', 'started', port=cfg['port'], mode=r.sub.mode)
    while True:
        try:
            r.tick()
        except Exception as e:
            log('error', 'tick_failed', error=redact(e)[:300])
        time.sleep(5)


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        pass
    except (ArenaError, OSError) as err:
        sys.exit('錯誤：' + redact(err))
