# -*- coding: utf-8 -*-
"""練蠱比賽：行情橋接與自動交卷（獨立程式，只讀行情，沒有任何下單功能）。

    python arena_bridge.py probe              檢查四類行情（只印通過與否，不印價格）
    python arena_bridge.py snapshot           產生一份快照（只存本機）
    python arena_bridge.py submit-test        隔離測試：第一版、第二版提交與回讀
    python arena_bridge.py run                常駐：唯讀介面＋排程
    python arena_bridge.py settle [日期]      盤後結算草稿（只存本機）
    python arena_bridge.py disable | enable   停用／恢復橋接（含看盤程式裡的報價旁路）
    python arena_bridge.py trial-code 代碼    請旁路在非交易時段試訂一個代碼
    python arena_bridge.py verify-code 代碼   用期交所官方日報比對試訂結果，寫進白名單（未核准）
    python arena_bridge.py approve-code 代碼 契約月份 最後交易日
                                              主辦人照期交所網站填月份（202701）和最後交易日（2027-01-20），相符才核准
    python arena_bridge.py confirm-settle 日期  主辦人確認結算，餘額和資格才會延續到下一個交易日

設定檔 config.json（參考 config.example.json）；金鑰只從環境變數讀：
FUGLE_API_KEY、GEMINI_API_KEY、ARENA_GITHUB_TOKEN（付費的三家另有 OPENAI／META／ANTHROPIC_API_KEY）
"""
import base64, collections, hashlib, json, os, random, re, ssl, sys, threading, time
import urllib.error, urllib.parse, urllib.request
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TW = timezone(timedelta(hours=8))
AIS = {'claude': 'Claude', 'gpt': 'GPT', 'gemini': 'Gemini', 'muse': 'Muse'}
KEY_ENV = {'gemini': 'GEMINI_API_KEY', 'gpt': 'OPENAI_API_KEY', 'muse': 'META_API_KEY', 'claude': 'ANTHROPIC_API_KEY'}
SECRET_ENV = list(KEY_ENV.values()) + ['FUGLE_API_KEY', 'ARENA_GITHUB_TOKEN']
STALE = {'index_future': 120, 'micro_future': 120, 'stock_future': 300, 'stock': 180}
SILENT_MAX = {'index_future': 120, 'micro_future': 60, 'stock_future': 180, 'stock': 180}   # 這個商品自己超過幾秒沒有任何更新＝中斷
CUTOFF_MARGIN = 15                   # 截止前幾秒就不再送出，避免送達時已經超過
CLOCK_TOLERANCE = 5                  # 行情時間比電腦時間晚：這個秒數以內算時鐘小誤差（標 clock_skew，不算即時），超過就整筆不用
FEED_DEAD = 15                       # 旁路檔超過幾秒沒更新＝看盤程式或旁路停了
V1_OPEN, V1_END, V2_OPEN, V2_END = '08:00', '08:30', '09:21', '09:30'   # 09:21：等 09:15–09:20 那根 5 分 K 走完
WINDOWS = {1: (V1_OPEN, V1_END), 2: (V2_OPEN, V2_END)}                    # 交卷時段只看版本，呼叫的人不能改
SETTLE_AT, SETTLE_GIVE_UP, SETTLE_LAST = '13:50', '14:45', '17:30'        # 最後一個：等期交所日報等到幾點
TAIFEX_DAILY = 'https://openapi.taifex.com.tw/v1/DailyMarketReportFut'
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


def strict_context():
    """嚴格憑證驗證：旗標明確打開，不靠各版 Python 的預設值。"""
    c = ssl.create_default_context()
    c.check_hostname, c.verify_mode = True, ssl.CERT_REQUIRED
    c.verify_flags |= ssl.VERIFY_X509_STRICT
    return c


_opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=strict_context()), _NoRedirect())
_local = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


class HttpError(ArenaError):
    def __init__(self, code, msg):
        super().__init__(f'HTTP {code} {msg}'); self.code = code


class CertError(ArenaError):
    """憑證驗證失敗。reason 是 OpenSSL 給的原因。"""
    def __init__(self, host, reason):
        super().__init__(f'{host} 憑證驗證失敗：{reason}'); self.reason = reason


def http_json(url, headers=None, payload=None, method=None, timeout=20, tries=3, local=False, sleep=time.sleep, before=None):
    """網路錯誤、429、5xx 會重試（間隔加倍）；其他 4xx 立刻失敗。before：每次真的送出前呼叫（限流用，重試也算）。"""
    data = None if payload is None else json.dumps(payload).encode()
    h = {'Accept': 'application/json', 'User-Agent': 'arena-bridge', **(headers or {})}
    if data is not None:
        h['Content-Type'] = 'application/json'
    host = urllib.parse.urlsplit(url).netloc
    for i in range(tries):
        if before:
            before()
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
            why = getattr(e, 'reason', e)
            if isinstance(why, ssl.SSLCertVerificationError):     # 重試也不會變好，直接失敗
                raise CertError(host, why.verify_message) from None
            err, wait = ArenaError(redact(f'{host} {type(e).__name__}: {e}')), None
        if wait and wait.isdigit() and int(wait) > 30:
            break                                                 # 對方要求等很久：不提早硬試，交給下一輪
        if i + 1 < tries:
            sleep(float(wait) if wait and wait.isdigit() else 2 ** i + random.random() / 2)
    raise err


# ---------------- 交易日 ----------------
HOLIDAY_BASE = 'https://www.twse.com.tw/rwd/zh/holidaySchedule/holidaySchedule?response=json&date='


def holiday_url(year):
    """一定要指定年度：證交所年底前就把預設換成明年的表（12/25 在主辦人電腦實際遇到）。"""
    return f'{HOLIDAY_BASE}{year:04d}0101'


def is_holiday_url(url):
    return re.fullmatch(re.escape(HOLIDAY_BASE) + r'20\d\d0101', url, re.ASCII) is not None


# 證交所公開的每日收盤資料，只用來核對正式收盤價
DAILY_CLOSE_URL = 'https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL'
NO_SKI = 'Missing Subject Key Identifier'


def compat_allowed(url):
    """相容模式只准這兩種網址，要完全相同：證交所休市日（只有年度可變）、每日收盤資料。"""
    return is_holiday_url(url) or url == DAILY_CLOSE_URL


def compat_context():
    """只關掉嚴格格式檢查；信任鏈、有效期限、網域是否相符都照常驗證。"""
    c = strict_context()
    c.verify_flags &= ~ssl.VERIFY_X509_STRICT
    return c


def _compat_get(url):
    """相容模式：只能 GET compat_allowed 准許的公開網址，不帶任何金鑰，也不跟著轉址。"""
    if not compat_allowed(url):
        raise ArenaError('相容模式只限證交所休市日和每日收盤資料')
    op = urllib.request.build_opener(urllib.request.HTTPSHandler(context=compat_context()), _NoRedirect())
    try:
        with op.open(urllib.request.Request(url, headers={'Accept': 'application/json', 'User-Agent': 'arena-bridge'}, method='GET'), timeout=20) as r:
            return json.loads(r.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        raise HttpError(e.code, urllib.parse.urlsplit(url).netloc) from None


def twse_json(url, log=lambda *a, **k: None):
    """每次都先用嚴格驗證。只有確認是「憑證缺少 Subject Key Identifier」才改用相容模式，而且一定留下紀錄。
    其他憑證錯誤（過期、來源不信任、網域不符、缺別的欄位）一律照樣失敗。"""
    try:
        return http_json(url)
    except CertError as e:
        if e.reason != NO_SKI or not compat_allowed(url):
            raise
        log('warn', 'tls_compat', host=urllib.parse.urlsplit(url).netloc, reason=e.reason, relaxed='VERIFY_X509_STRICT')
        return _compat_get(url)


class Calendar:
    """證交所休市日，每天重查。當天查不到就回傳 None（不確定），不沿用前幾天的舊資料；排程一律停止。"""
    def __init__(self, cache, extra_closed=(), fetch=None, log=lambda *a, **k: None, clock=now_tw):
        fetch = fetch or (lambda url: twse_json(url, log))
        self.cache, self.extra, self.fetch, self.log, self.clock = cache, set(extra_closed), fetch, log, clock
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
        today = self.clock().date().isoformat()
        c = load_json(self.cache, {})
        if c.get('fetched') != today:
            c = {}
            if time.time() - self.tried > 60:
                self.tried = time.time()
                try:
                    p = self.parse(self.fetch(holiday_url(self.clock().year)))
                    if p['closed']:
                        c = dict(p, fetched=today); save_json(self.cache, c)
                except Exception as e:                            # 斷線、格式變了都一樣：不確定
                    self.log('warn', 'calendar_fetch_failed', error=redact(e)[:160])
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


# ---------------- K 棒與資料完整性 ----------------
def session_of(kind, ts):
    """ts 所在盤的 (開始, 結束)；收盤那一刻也算同一盤。不在交易時段回 None。"""
    d = datetime.fromtimestamp(ts, TW)
    day0 = d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    spans = [(540, 810)] if kind == 'stock' else [(525, 825)]
    if kind in ('index_future', 'micro_future'):
        spans += [(900, 1740), (-540, 300)]
    for a, b in spans:
        if day0 + a * 60 <= ts <= day0 + b * 60:
            return day0 + a * 60, day0 + b * 60
    return None


def minute_states(m1, cover, start, end):
    """每一分鐘是哪一種：trade 有成交、no_trade 有收到資料但沒成交、outage 行情中斷、missing 缺資料。
    cover 是「確定完整收到資料」的分鐘；來源給不出來（None）時，沒有 K 棒一律算 missing，不當成沒成交。"""
    have, cov = {int(b[0]) for b in m1}, None if cover is None else {int(x) for x in cover}
    out = {}
    for t in range(int(start), int(end), 60):
        if cov is None:
            out[t] = 'trade' if t in have else 'missing'
        else:
            out[t] = 'outage' if t not in cov else 'trade' if t in have else 'no_trade'
    return out


def bars5(m1, now_ts, states):
    """1 分 K → 5 分 K。五分鐘都走完、而且每一分鐘都確定有完整資料，才會產生。"""
    out = {}
    for t, o, h, l, c, v in sorted(m1):
        k = int(t) // 300 * 300
        if k + 300 > now_ts or any(states.get(k + i * 60) not in ('trade', 'no_trade') for i in range(5)):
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
                bid=None, ask=None, volume=None, source_ts=None, received_ts=None, feed_ts=None, m1=[], cover=None, error=reason)


# ---------------- 行情來源 ----------------
class WatchTx:
    """大台：讀本機看盤程式的 GET 介面。永遠不送 POST。"""
    def __init__(self, base, fetch=http_json):
        host = urllib.parse.urlsplit(base).hostname
        if host not in ('127.0.0.1', 'localhost', '::1'):
            raise ArenaError('watch_url 只能是本機位址')
        self.base, self.fetch = base.rstrip('/'), fetch

    def tx(self):
        d = self.fetch(self.base + '/data', local=True, timeout=5)
        k = self.fetch(self.base + '/ta/data?k=TX00&tail=1', local=True, timeout=15)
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
        r.update(name=name or '台指近', source_ts=ts, feed_ts=ts, received_ts=got, m1=m1, volume=q.get('vol'),
                 **{f: num(q.get(f)) for f in ('last', 'ref', 'open', 'high', 'low', 'bid', 'ask')})
        if len(m1) >= 60:
            r['since'] = m1[0][0]                           # 只拿最近 60 根，更早的不列入完整性檢查
        if not r['last']:
            r['error'] = '看盤程式沒有大台價格'
        return r

    def overseas(self):
        f = self.fetch(self.base + '/market/data', local=True, timeout=10).get('foreign') or {}
        return [dict(symbol=s, name=v.get('name'), last=v.get('last'), ref=v.get('ref'), source=v.get('src'),
                     source_time=iso(v['t']) if num(v.get('t')) else None) for s, v in f.items()]


def third_wed(y, m):
    d = date(y, m, 1)
    return d + timedelta(days=(2 - d.weekday()) % 7 + 14)


def last_trading_day(y, m, cal):
    """契約月份的第三個星期三，遇休市順延。休市日查不到就回 None，不猜。"""
    d = third_wed(y, m)
    for _ in range(15):
        td = cal.is_trading_day(d)
        if td is None:
            return None
        if td:
            return d
        d += timedelta(days=1)
    return None


class Whitelist:
    """群益代碼白名單。每一筆都要有期交所日報的比對證據（商品、月份、日期），
    以及主辦人照期交所公告填的契約月份和最後交易日，三方一致才能用。"""
    def __init__(self, feed_dir):
        self.path = os.path.join(feed_dir, 'whitelist.json')

    def all(self):
        return (load_json(self.path, {}) or {}).get('contracts') or []

    def save(self, entries):
        save_json(self.path, {'contracts': entries})

    @staticmethod
    def problem(e, cal):
        code, prod, mon, ltd = (str(e.get(k, '')) for k in ('code', 'product', 'month', 'last_trading_day'))
        if e.get('approved') is not True:
            return '主辦人還沒核准'
        ev, of = e.get('evidence') or {}, e.get('official') or {}
        if not e.get('name') or not code.isalnum() or not re.fullmatch(r'\d{6}', mon):
            return '缺少名稱、代碼或契約月份'
        if (ev.get('product'), ev.get('month')) != (prod, mon) or not re.fullmatch(r'20\d{6}', str(ev.get('date', ''))):
            return '沒有相符的期交所日報證據'
        if (of.get('month'), of.get('last_trading_day')) != (mon, ltd):
            return '契約月份或最後交易日還沒照期交所公告確認'
        if e.get('kind') == 'micro_future':
            if prod != 'TMF' or code.startswith(('TX', 'MTX', 'MX')):
                return '不是微型臺指（TMF）'
        elif e.get('kind') != 'stock_future' or not re.fullmatch(r'[A-Z]{2}F', prod) or prod in ('TMF', 'TXF', 'MXF') \
                or not re.fullmatch(r'[1-9]\d{3}', str(e.get('stock', ''))):
            return '商品類別不對'
        elif e.get('shares') != 2000 or '小型' in e['name']:
            return '不是一般個股期（2,000 股）'
        try:
            want = last_trading_day(int(mon[:4]), int(mon[4:]), cal)
        except ValueError:
            return '契約月份不對'
        if want is None:
            return '休市日查不到，無法確認最後交易日'
        return None if want.isoformat() == ltd else '最後交易日和契約月份對不上'

    def pick(self, kind, today, stock=None, cal=None):
        """近月合約；沒有就回 (None, 原因)，不會拿別的月份或商品代替。"""
        es = [e for e in self.all() if e.get('kind') == kind and (kind == 'micro_future' or e.get('stock') == stock)]
        if not es:
            return None, '白名單沒有這個商品'
        y, m = today.year, today.month
        ltd = last_trading_day(y, m, cal)
        if ltd is None:
            return None, '休市日查不到，無法確認近月合約'
        if today > ltd:
            y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        near = f'{y}{m:02}'
        why = [self.problem(e, cal) for e in es]
        ok = [e for e, w in zip(es, why) if not w and e['month'] == near]
        if len(ok) == 1:
            return ok[0], None
        if ok:
            return None, f'近月 {near} 有兩個以上的代碼，無法確認'
        return None, next((w for w in why if w), None) or f'白名單沒有近月 {near} 的合約'


def daily_rows(records, day):
    """期交所每日行情裡「剛好是 day 這一天」的資料：{(商品, 月份): {盤別: {欄位}}}。沒有這一天就是空的。"""
    def f(x):
        try:
            return float(str(x).replace(',', ''))
        except ValueError:
            return None
    rows = {}
    for r in records:
        d, mon = re.sub(r'\D', '', str(r.get('Date', ''))), str(r.get('ContractMonth(Week)', '')).strip()
        if d == day.strftime('%Y%m%d') and re.fullmatch(r'\d{6}', mon):
            rows.setdefault((str(r.get('Contract', '')).strip(), mon), {})[str(r.get('TradingSession', '')).strip()] = \
                dict({k.lower(): f(r.get(k)) for k in ('Open', 'High', 'Low', 'Last', 'Volume')}, date=d)
    return rows


OHLC = ('open', 'high', 'low', 'last')


def match_daily(quote, records, day):
    """試訂到的開高低收 對 期交所同一天的每日行情。日期要完全相同，而且只有剛好一個（商品, 月份）相同才算數。"""
    rows = daily_rows(records, day)
    if not rows:
        raise ArenaError(f'期交所日報還沒有 {day} 的資料，不能拿別天的來比對；請晚一點再試')
    want, hits = [quote.get(k) for k in OHLC], set()
    if None in want:
        raise ArenaError('試訂的報價不完整，不能比對')
    for key, s in rows.items():
        a, n = ([x.get(k) for k in OHLC] if x else None for x in (s.get('一般'), s.get('盤後')))
        if a and None not in a:
            hits.add(key) if a == want else None
            if n and None not in n and [n[0], max(a[1], n[1]), min(a[2], n[2]), a[3]] == want:
                hits.add(key)
    if len(hits) != 1:
        raise ArenaError(f'比對到 {len(hits)} 個商品（要剛好 1 個），不能確認代碼')
    return hits.pop() + (day.strftime('%Y%m%d'),)


def stock_futures_list(path):
    """看盤程式從期交所抓的股期清單：{股票代號: 一般股期商品代碼}。沒有清單回 None。"""
    c = load_json(path, {}).get('codes')
    return {k: v['fc'] for k, v in c.items() if v.get('fc')} if c else None


def verify_code(cfg, code, fetch=http_json, clock=now_tw):
    t = (load_json(os.path.join(cfg['feed_dir'], 'trials.json'), {}) or {}).get(code) or {}
    if t.get('result') != 'captured':
        raise ArenaError(f'{code} 沒有試訂成功的紀錄（{t.get("result", "還沒試")}）')
    day = datetime.fromtimestamp(t['at'], TW)
    if day > clock() + timedelta(seconds=CLOCK_TOLERANCE):
        raise ArenaError('試訂時間在未來，請檢查電腦時鐘')
    if day.weekday() >= 5 or not '13:50' <= day.strftime('%H:%M') < '14:55':
        raise ArenaError('要用交易日 13:50～14:50 試訂的結果比對')
    got = t['quote'].get('quoted_at')
    if not got or not t.get('started_at') or got < t['started_at'] or datetime.fromtimestamp(got, TW).date() != day.date():
        raise ArenaError('報價不是這次試訂之後、當天收到的，請重新試訂')
    prod, mon, d = match_daily(t['quote'], fetch(TAIFEX_DAILY, timeout=60), day.date())
    e = dict(code=code, name=t['quote']['name'], product=prod, month=mon, approved=False,
             evidence=dict(source='期交所每日行情', product=prod, month=mon, date=d, quote=t['quote'],
                           verified_at=now_tw().isoformat(timespec='seconds')))
    if prod == 'TMF':
        e['kind'] = 'micro_future'
    else:
        st = [c for c, fc in (stock_futures_list(cfg['sf_list']) or {}).items() if fc + 'F' == prod]
        if len(st) != 1:
            raise ArenaError(f'{code} 是 {prod}，不是微台也不是一般個股期（小型股期不收），不寫入')
        e.update(kind='stock_future', stock=st[0], shares=2000)
    w = Whitelist(cfg['feed_dir'])
    w.save([x for x in w.all() if x.get('code') != code] + [e])
    return e


def approve_code(cfg, code, month, ltd, cal):
    """month、ltd 由主辦人照期交所網站填；和日報證據、行事曆推算的都一致才核准。"""
    w = Whitelist(cfg['feed_dir']); es = w.all()
    hit = [e for e in es if e.get('code') == code]
    if len(hit) != 1:
        raise ArenaError('白名單沒有這個代碼，請先 verify-code')
    e = dict(hit[0], approved=True, last_trading_day=ltd,
             official=dict(month=month, last_trading_day=ltd, confirmed_at=now_tw().isoformat(timespec='seconds')))
    bad = Whitelist.problem(e, cal)
    if bad:
        raise ArenaError('不能核准：' + bad)
    w.save([e if x is hit[0] else x for x in es])
    return e


class CapitalTap:
    """微台、個股期：讀 arena_tap.py 寫的檔案。只認白名單，名稱也要逐字相同。"""
    def __init__(self, folder):
        self.folder, self.white = folder, Whitelist(folder)

    def load(self):
        if os.path.exists(os.path.join(self.folder, 'DISABLED')):
            raise ArenaError('橋接已停用')
        for _ in range(5):                                        # Windows 上剛好碰到對方在換檔會讀取失敗，重讀即可
            j = load_json(os.path.join(self.folder, 'quotes.json'), None)
            if j:
                break
            time.sleep(0.05)
        if not j:
            raise ArenaError('沒有群益旁路檔（arena_tap 還沒安裝或沒開看盤程式）')
        age = time.time() - (j.get('written_at') or 0)
        if age < -CLOCK_TOLERANCE:
            raise ArenaError('群益旁路檔的時間在未來，請檢查電腦時鐘')
        if age > FEED_DEAD:
            raise ArenaError(f'群益旁路檔已 {int(age)} 秒沒更新')
        return j

    def future(self, j, kind, today, stock=None, cal=None):
        id_ = 'TMF' if kind == 'micro_future' else f'{stock}F'
        e, why = self.white.pick(kind, today, stock, cal)
        no = lambda s: blank(id_, kind, s, 'capital_tap') | {'underlying': stock}
        if not e:
            return no(why)
        qs = j.get('quotes') or {}
        q = qs.get(e['code'])
        if not q:
            return no(f'群益沒有 {e["code"]} 的報價')
        if q.get('name') != e['name']:
            return no(f'{e["code"]} 的名稱和白名單不同，拒絕使用')
        tx, same = qs.get('TX00') or {}, ('last', 'open', 'high', 'low', 'volume')
        if q.get('volume') and all(q.get(f) == tx.get(f) for f in same):
            return no('和大台資料完全相同，疑似代碼對應錯誤，拒絕使用')
        r = no(None)
        r.update(name=q['name'], contract_month=e['month'], product=e['product'], source_ts=q.get('trade_at'), received_ts=q.get('received_at'),
                 feed_ts=q.get('received_at'), m1=q.get('bars') or [], cover=q.get('cover') or [], volume=q.get('volume'),
                 **{f: num(q.get(f)) for f in ('last', 'ref', 'open', 'high', 'low', 'bid', 'ask')})
        if not r['last']:
            r['error'] = '沒有成交價'
        return r


class Fugle:
    """現股：富果免費方案（每分鐘 60 次，這裡最多用 50 次）。"""
    BASE = 'https://api.fugle.tw/marketdata/v1.0/stock/intraday/'

    def __init__(self, fetch=http_json, rpm=50, sleep=time.sleep):
        self.fetch, self.rpm, self.sleep = fetch, rpm, sleep
        self.calls, self.lock = collections.deque(), threading.Lock()

    def _slot(self):
        """每次真的送出前（包括重試）都先排隊拿一個名額。"""
        with self.lock:
            while len(self.calls) >= self.rpm and time.time() - self.calls[0] < 60:
                self.sleep(max(0.05, 60 - (time.time() - self.calls[0])))
            if len(self.calls) >= self.rpm:
                self.calls.popleft()
            self.calls.append(time.time())

    def _get(self, path):
        key = os.environ.get('FUGLE_API_KEY', '').strip()
        if not key:
            raise ArenaError('沒有設定 FUGLE_API_KEY')
        return self.fetch(self.BASE + path, headers={'X-API-KEY': key}, before=self._slot)

    def stock(self, code):
        if not re.fullmatch(r'\d{4,6}[A-Z]?', code):
            return blank(code, 'stock', '股票代號格式不對', 'fugle')
        q = self._get('quote/' + code)
        c = self._get(f'candles/{code}?timeframe=1')
        got = time.time()
        if q.get('symbol') != code or c.get('symbol') != code:
            return blank(code, 'stock', '回傳的股票代號不符', 'fugle')
        if q.get('date') != c.get('date'):
            return blank(code, 'stock', '報價和 K 線不是同一天', 'fugle')
        m1 = sorted([int(datetime.fromisoformat(b['date']).timestamp()), b['open'], b['high'], b['low'], b['close'], b['volume']]
                    for b in c.get('data') or [])
        bid, ask = (q.get('bids') or [{}])[0], (q.get('asks') or [{}])[0]
        ts = q.get('lastUpdated')
        r = blank(code, 'stock', None, 'fugle')
        r.update(name=q.get('name') or '', last=num(q.get('lastPrice')), ref=num(q.get('previousClose')),
                 open=num(q.get('openPrice')), high=num(q.get('highPrice')), low=num(q.get('lowPrice')),
                 bid=num(bid.get('price')), ask=num(ask.get('price')), volume=(q.get('total') or {}).get('tradeVolume'),
                 source_ts=ts / 1e6 if num(ts) else None, received_ts=got, m1=m1)
        got_v, tot = sum(b[5] for b in m1), num(r['volume'])
        r['volume_ok'] = bool(tot and got_v and any(abs(got_v / tot / u - 1) < 1e-9 for u in (1, 1000, .001)))   # 張、股單位都接受，但要完全相等
        r['closed'], r['date'] = q.get('isClose') is True, q.get('date')
        if not r['last']:
            r['error'] = '沒有成交價'
        return r

    def settle_cover(self, rows):
        """每檔只看自己：K 線總量等於自己的報價總量，自己最後更新以前的空白分鐘才能當成「沒成交」。
        量對不上就不給 cover，空白一律算缺資料。別檔有沒有在動不算證據。"""
        for r in rows:
            r['feed_ts'] = r['source_ts']
            s = r['m1'] and session_of('stock', r['m1'][0][0])
            if s and r.get('volume_ok') and r['source_ts']:
                end = s[1] if r.get('closed') else min(s[1], r['source_ts'])
                r['cover'] = [t for t in range(int(s[0]), int(end), 60) if t + 60 <= end]
        return rows


# ---------------- 快照（四家共用） ----------------
def bad_bars(m1, ts):
    for t, o, h, l, c, v in (b[:6] for b in m1):
        if t > ts + CLOCK_TOLERANCE:
            return 'K 線時間在未來'
        if not all(num(x) for x in (o, h, l, c)) or not l <= min(o, c) <= max(o, c) <= h or v < 0:
            return 'K 線的價格或量不合理'
    return None


def clock_lead(raw, ts):
    """這筆行情的時間（來源、更新、收到、最後一根 K 棒）最多比電腦時間晚幾秒；沒有比較晚就是 0。"""
    lead = max([raw.get(k) or 0 for k in ('source_ts', 'feed_ts', 'received_ts')] + [b[0] for b in raw['m1']]) - ts
    return round(lead, 3) if lead > .001 else 0


def finish(raw, now, trading):
    """原始行情 → 對外格式。狀態：
    fresh 即時｜clock_skew 時間比電腦晚一點點（容忍值以內），不當即時｜no_recent_trade 有連線但一陣子沒成交｜outage 行情中斷｜missing 當盤有缺資料｜stale 過期或無法判斷
    closed 非交易時段｜unavailable 沒有資料。只有 fresh 的 usable 是 true。"""
    ts = now.timestamp()
    r = {k: v for k, v in raw.items() if k not in ('m1', 'cover', 'source_ts', 'received_ts', 'feed_ts', 'since', 'closed', 'volume_ok')}
    src, feed, m1 = raw.get('source_ts'), raw.get('feed_ts'), sorted(raw['m1'])
    age = None if src is None else round(ts - src, 1)
    lead = clock_lead(raw, ts)
    err = bad_bars(m1, ts) or ('行情時間比電腦時間還晚，請檢查電腦時鐘' if lead > CLOCK_TOLERANCE else None)
    if err and not raw['error']:                                  # 時間或數字不合理：整筆不用
        r['error'], m1 = err, []
        r.update({k: None for k in ('last', 'ref', 'open', 'high', 'low', 'bid', 'ask', 'volume')})
    live = in_session(raw['kind'], now, trading)
    ses = session_of(raw['kind'], ts) if live else session_of(raw['kind'], m1[-1][0]) if m1 else None
    states, rows = {}, []
    if ses:
        upto = min(ses[1], (min(ts, feed or ts) if live else ts) // 60 * 60)
        states = minute_states(m1, raw.get('cover'), max(ses[0], raw.get('since') or 0), upto)
        rows = [b for b in m1 if ses[0] <= b[0] <= ses[1] and b[0] + 60 <= ts]
    count = {k: sum(v == k for v in states.values()) for k in ('trade', 'no_trade', 'outage', 'missing')}
    if raw['error']:
        st = 'unavailable'
    elif err:
        st = 'stale'
    elif not live:
        st = 'closed'
    elif age is None or feed is None:
        st = 'stale'
    elif lead:
        st = 'clock_skew'; r['error'] = f'行情時間比電腦時間晚 {lead} 秒，請同步電腦時鐘'
    elif ts - feed > SILENT_MAX[raw['kind']]:
        st = 'outage'
    elif count['outage'] or count['missing']:
        st = 'missing'
    elif age > STALE[raw['kind']]:
        st = 'no_recent_trade'
    else:
        st = 'fresh'
    r['first_bar'] = iso(rows[0][0]) if rows else None
    r.update(status=st, usable=st == 'fresh', source_time=iso(src), received_time=iso(raw.get('received_ts')), feed_time=iso(feed),
             age_seconds=age, clock_lead_seconds=lead, minutes=count, bars_1m=show_bars(rows[-45:], 1), bars_5m=show_bars(bars5(rows, ts, states)[-60:], 5))
    return r


def digest(obj):
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


class Market:
    def __init__(self, cfg, calendar, log, watch=None, tap=None, fugle=None, clock=now_tw, sleep=time.sleep):
        self.cfg, self.cal, self.log, self.clock, self.sleep = cfg, calendar, log, clock, sleep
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

    def futures(self, stocks):
        today = self.clock().date()
        try:
            j, why = self.tap.load(), None
        except ArenaError as e:
            j, why = {}, str(e)
        out = []
        for kind, s in [('micro_future', None)] + [('stock_future', s) for s in stocks]:
            id_ = 'TMF' if s is None else f'{s}F'
            out.append(self._try(id_, kind, lambda: blank(id_, kind, why, 'capital_tap') if why else self.tap.future(j, kind, today, s, self.cal)))
        return out

    def daily(self, day):
        return daily_rows(http_json(TAIFEX_DAILY, timeout=60), day)

    def stocks(self, codes):
        rows = [self._try(c, 'stock', lambda c=c: self.fugle.stock(c)) for c in codes]
        return self.fugle.settle_cover(rows)

    def build(self):
        """抓一次、凍結、編號。四家拿到的是同一個檔案的內容。"""
        with self.lock:
            now = self.clock()
            raws = [self._try('TX', 'index_future', self.watch.tx)] + self.futures(self.cfg['futures'])
            raws += self.stocks(self.cfg['stocks'])
            try:
                overseas = self.watch.overseas()
            except Exception as e:
                overseas = []; self.log('warn', 'overseas_unavailable', reason=redact(e)[:160])
            now = self.clock()
            lead = max(clock_lead(r, now.timestamp()) for r in raws)
            waited = lead if 0 < lead <= CLOCK_TOLERANCE else 0
            if waited:                                            # 等電腦時間追上再判斷；追不上就會標 clock_skew
                self.sleep(waited + .01); now = self.clock()
            body = dict(schema=1, as_of=now.isoformat(timespec='seconds'), timezone='Asia/Taipei',
                        trading_day=self.cal.is_trading_day(now.date()),
                        bar_time='start 含、end 不含；5 分 K 只列已經走完、而且五分鐘資料都完整的，缺的時段不可自己補',
                        rule='usable=false 的行情不可當成即時價；TMF 是微台，TX 是大台，不可互相代替；ref 是 source_time 那一天的前一日收盤，盤前看到的 last 是上一個交易日的收盤',
                        time_limits=dict(future_tolerance_seconds=CLOCK_TOLERANCE, waited_seconds=waited, stale_seconds=STALE, silent_seconds=SILENT_MAX),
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
        raws = self.stocks(st) + (self.futures(fu)[1:] if fu else [])
        now = self.clock()
        return [finish(r, now, self.cal.is_trading_day) for r in raws]


# ---------------- 作業格式 ----------------
SECTIONS = ('台指期規則', '個股期', '現股當沖')
FIELDS = ('條件', '動作', '停損', '出場', '失效條件', '理由', '代號', '規格', '方向', '進場條件', 'T1', 'T2')


def head(text, name):
    m = re.search(rf'^\s*{name}\s*[:：]\s*(.*)$', text, re.M)
    return m[1].strip() if m else None


def version_of(text):
    """作業標頭的版本：1、2，或 None（沒寫、看不懂、兩個都寫）。submission_check.py 有一份相同規則，測試會比對兩邊。"""
    v = head(text or '', '版本') or ''
    m = re.match(r'(?:第|[vV])?\s*([一二12１２])\s*(?:版|$|(?=[\s(（]))(.*)$', v)
    if not m:
        return None
    num = lambda c: '一二三四五'.find(c) + 1 or int(c)
    main, rest = num(m[1]), m[2]
    for x in re.finditer(r'第\s*([一二三四五\d])\s*版|(?<![A-Za-z])[vV]\s*(\d)(?!\d)|(?<![\d第])([一二三四五\d])\s*版|(?<!\d)[/／、,，&＆+＋~～及和與跟或至到-]\s*([一二12１２])(?=\s*(?:$|[)）/／、，]))', rest):
        other = num(next(g for g in x.groups() if g))
        if other == main:
            continue
        # 提到另一版：只有第二版說明自己是在修正第一版，才不算模糊；其他版次（第三版等）一律拒絕
        before = re.search(r'(修正|修改|更新|取代|調整|沿用|延續|參考|依據|根據|原)了?\s*$', rest[:x.start()])
        after = re.match(r'\s*的?\s*(作廢|取消|失效|修正|修改|更新|調整)', rest[x.end():])
        if (main, other) != (2, 1) or not (before or after) or not re.search('第|版', x[0]):
            return None
    return main


def ai_of(text):
    """作業標頭的選手：名稱要完全相同（不分大小寫），後面只能加括號說明。認不出來回 None。"""
    m = re.fullmatch(r'([A-Za-z]+)\s*(?:[(（]([^()（）]*)[)）])?', head(text or '', 'AI') or '')
    ai = m and next((a for a, n in AIS.items() if n.lower() == m[1].lower()), None)
    if not ai or any(n.lower() in (m[2] or '').lower() for a, n in AIS.items() if a != ai):
        return None                                               # 括號裡又寫了別家的名字：不猜
    return ai


def no_trade(inline):
    """段落寫的是不是「沒有要交易」：只接受「無」，或「無（說明）」；說明不能是還沒決定。"""
    m = re.fullmatch(r'無\s*[。.]?\s*(?:[(（](.*)[)）])?\s*[。.]?', re.sub(r'\s+#.*$', '', inline).strip())
    return bool(m) and not re.search(r'無法|不確定|不知道|待確認|待定|未定|看不懂|查不到|視情況|看情況', m[1] or '')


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


def lead_price(s):
    """欄位開頭就是明確價格（後面只能是單位、括號或句尾）才回傳數字。"""
    m = re.match(r'\s*(\d[\d,]*(?:\.\d+)?)\s*(?:元|點)?\s*(?:$|[（(，,；;。])', s or '')
    return float(m[1].replace(',', '')) if m else None


def leak_check(text):
    """要公開到 GitHub 的內容不能有金鑰、帳戶資料或原始行情。"""
    e = []
    if any(len(v) > 5 and v in text for v in (os.environ.get(k, '') for k in SECRET_ENV)) or re.search(
            r'gh[pousr]_\w{16}|github_pat_\w{16}|AIza[\w-]{20}|sk-[\w-]{16}|(?i:bearer)\s+[\w.-]{16}|-----BEGIN', text):
        e.append('內容含有金鑰或 Token')
    if re.search(r'(帳號|帳戶號碼|身分證|密碼)\s*[:：=]\s*[A-Za-z]?\d{5,}|\b[A-Z][12]\d{8}\b', text):
        e.append('內容含有帳戶資料')
    if re.search(r'"?(bars_[15]m|snapshot_id|source_time|sha256)"?\s*[:：]\s*["\[{]', text) or \
            len(re.findall(r'^[^\w\n]*(?:\d{4}\S{1,8}[ \tT]*)?\d{1,2}:\d{2}(?::\d{2})?(?:[^\w\n]+\d[\d.]*){4,}[^\w\n]*$', text, re.M)) >= 5:
        e.append('內容含有原始行情')
    if len(text.encode()) > 65536:
        e.append('內容太長（上限 64 KB）')
    return e


def validate_plan(text, ai, version, day, sf=None):
    """回傳不合格的原因；空的才可以交。sf：有股期的股票清單，None 表示不檢查這一項。"""
    e = leak_check(text)
    if version_of(text) != version:
        e.append(f'版本要寫第{"一" if version == 1 else "二"}版')
    d = re.findall(r'(\d{4})\D(\d{1,2})\D(\d{1,2})', head(text, '日期') or '')
    if not any(tuple(map(int, x)) == (day.year, day.month, day.day) for x in d):
        e.append('日期不是今天')
    if ai_of(text) != ai:
        e.append(f'AI 名稱不符，要寫「{AIS[ai]}」')
    if version == 2 and not re.match(r'\s*修改紀錄\s*[:：]', text):
        e.append('第二版最上面要寫修改紀錄')
    for n in ('大盤看法', '信心', '昨收資料', '參考昨天'):
        if head(text, n) is None:
            e.append(f'缺少「{n}」')
    for n in ('版本', '日期', 'AI') + SECTIONS:
        if len(re.findall(rf'^{n}\s*[:：]', text, re.M)) > 1:
            e.append(f'「{n}」寫了兩次')
    if head(text, '大盤看法') is not None and not head(text, '大盤看法').startswith(('偏多', '偏空', '盤整')):
        e.append('大盤看法要是偏多、偏空或盤整')
    if head(text, '信心') is not None and not re.match(r'[1-5](?![\d.])', head(text, '信心')):
        e.append('信心要是 1 到 5')
    p = parse_plan(text)
    for s in SECTIONS:
        m = re.search(rf'^{s}[ \t]*[:：][ \t]*(.*)$', text, re.M)
        if not m:
            e.append(f'缺少「{s}」')
        elif not p[s] and not no_trade(m[1]):
            e.append(f'{s}看不懂；沒有要交易請只寫「無」')
        elif p[s] and m[1].startswith('無'):
            e.append(f'{s}寫了「無」又列了單')
    need = {'台指期規則': ('條件', '動作', '停損', '出場', '失效條件', '理由')}
    for s in SECTIONS:
        for i, it in enumerate(p[s], 1):
            miss = [f for f in need.get(s, ('代號', '方向', '進場條件', '停損', 'T1', 'T2', '失效條件', '理由')) if not it.get(f)]
            if miss:
                e.append(f'{s}第 {i} 筆缺少：{"、".join(miss)}')
            stop, t1, t2 = (lead_price(it.get(f)) for f in ('停損', 'T1', 'T2'))
            sg = side_of(it.get('方向') or it.get('動作'))
            for f in ('條件', '進場條件', '停損', 'T1', 'T2'):
                if it.get(f) and not re.search(r'\d', it[f]):
                    e.append(f'{s}第 {i} 筆的{f}沒有明確的價格或時間')
            if sg and s != '台指期規則' and any(a is not None and b is not None and (b - a) * sg <= 0 for a, b in ((stop, t1), (stop, t2))) \
                    or sg and t1 is not None and t2 is not None and (t2 - t1) * sg < 0:
                e.append(f'{s}第 {i} 筆的停損、T1、T2 順序和方向不合')
            if s == '台指期規則' and re.search(r'大台|小台|小型臺指|小型台指|\bM?TX\b', it.get('條件', '')):
                e.append(f'{s}第 {i} 筆不是微台')
        if s == '台指期規則':
            continue
        if any(not re.match(r'[0-9]{4,6}(?!\d)', i.get('代號', '')) for i in p[s]):
            e.append(f'{s}有代號看不懂')
        ks = [(c, side_of(i.get('方向'))) for i in p[s] for c in codes_in([i])]
        if len(set(ks)) != len(ks):
            e.append(f'{s}同一檔同方向寫了兩次')
        if s == '個股期':
            if any(i.get('規格') and not re.match(r'(一般|小型)', i['規格']) for i in p[s]):
                e.append('個股期的規格要是一般或小型')
            no = [c for c in codes_in(p[s]) if sf is not None and c not in sf]
            if no:
                e.append(f'個股期不在期交所股期清單：{"、".join(no)}')
        for sg, nm in ((1, '多'), (-1, '空')):
            if sum(side_of(i.get('方向')) == sg for i in p[s]) > (3 if s == '個股期' else 5):
                e.append(f'{s}{nm}方超過檔數上限')
        if any(side_of(i.get('方向')) == 0 for i in p[s]):
            e.append(f'{s}有方向看不懂')
        bad = [c for c in codes_in(p[s]) if c in BANNED]
        if bad:
            e.append(f'{s}有禁止交易的股票：{"、".join(bad)}')
    return e


# ---------------- 交卷（只能新建，沒有任何覆蓋寫入的程式碼） ----------------
def blob_sha(text):
    b = text.encode('utf-8')
    return hashlib.sha1(b'blob %d\0' % len(b) + b).hexdigest()


class Submitter:
    """寫入只有一種：建立原本不存在的檔案（不帶 sha 的 PUT，檔案已存在時 GitHub 會拒絕）。
    是不是自己交的，看 commit 訊息裡的一次性編號，不看內容像不像。"""
    def __init__(self, cfg, log, clock=now_tw, api=None, token=None, sleep=None):
        g = cfg['github']
        self.repo, self.branch, self.mode = g['repo'], g['branch'], g.get('mode', 'test')
        if not re.fullmatch(r'[\w.-]+/[\w.-]+', self.repo) or not re.fullmatch(r'[\w./-]+', self.branch) or '..' in self.branch:
            raise ArenaError('repo 或 branch 格式不對')
        if self.mode not in ('test', 'live'):
            raise ArenaError('github.mode 只能是 test 或 live')
        if self.mode == 'test' and self.branch in ('main', 'master'):
            raise ArenaError('測試模式不能寫 main')
        self.receipts = os.path.join(cfg['data_dir'], 'receipts_%s.json' % self.mode)
        self.stop_file = os.path.join(cfg['feed_dir'], 'DISABLED')
        self.log, self.clock, self.token, self.api = log, clock, token, api or self._api
        self.sleep, self.sf_list = sleep or time.sleep, cfg.get('sf_list')
        self.locks = {a: threading.Lock() for a in AIS}            # 每家各自排隊，一家卡住不影響別家
        self.put_lock, self.rec_lock = threading.Lock(), threading.Lock()
        self._mode_ok()

    def _mode_ok(self):
        if self.mode == 'live' and os.environ.get('ARENA_LIVE') != 'YES':
            raise ArenaError('正式模式要另外設定環境變數 ARENA_LIVE=YES')

    def _api(self, method, rel, payload=None, timeout=20):
        tok = self.token or os.environ.get('ARENA_GITHUB_TOKEN', '').strip()
        if not tok:
            raise ArenaError('沒有設定 ARENA_GITHUB_TOKEN')
        return http_json(f'https://api.github.com/repos/{self.repo}{rel}',
                         {'Authorization': 'Bearer ' + tok, 'X-GitHub-Api-Version': '2022-11-28'}, payload, method,
                         timeout=timeout, tries=2 if method == 'GET' else 1)      # 寫入失敗不直接重送，先重新檢查一遍

    def path(self, ai, version, day, run=''):
        if ai not in AIS or version not in (1, 2):
            raise ArenaError('不認得的參賽者或版本')
        if day != self.clock().date():
            raise ArenaError('只能交今天的作業，不能動歷史檔案')
        if self.mode == 'test':
            if run and not re.fullmatch(r'\d{6}', run):
                raise ArenaError('測試編號格式不對')
            return f'test/arena-bridge/{day.isoformat()}{"-" + run if run else ""}/{ai}_v{version}.md'
        if run:
            raise ArenaError('正式模式沒有測試編號')
        return f'{day.isoformat()}/{ai}{"_v2" if version == 2 else ""}.md'      # 第二版另存新檔，不動第一版

    def seconds_left(self, version, day, run=''):
        """時段只由版本決定。唯一例外是 submit-test 的獨立測試資料夾（測試模式、有測試編號）。"""
        if run and self.mode == 'test':
            return 60
        now = self.clock()
        a, b = (datetime.combine(day, datetime.strptime(x, '%H:%M').time(), TW) for x in WINDOWS[version])
        if now < a:
            raise ArenaError('還沒到交卷時間')
        left = (b - now).total_seconds() - CUTOFF_MARGIN
        if left <= 0:
            raise ArenaError('已經截止，不交')
        return left

    def _alive(self):
        if os.path.exists(self.stop_file):
            raise ArenaError('橋接已停用')
        self._mode_ok()

    def preflight(self, ai, version, day, run):
        """每次寫入（包括重試）前全部重做一次。"""
        self._alive()
        path = self.path(ai, version, day, run)
        self.seconds_left(version, day, run)
        r = self.api('GET', '')
        if r.get('full_name', '').lower() != self.repo.lower() or r.get('archived') or r.get('disabled'):
            raise ArenaError('repo 不符或已封存')
        if not (r.get('permissions') or {}).get('push'):
            raise ArenaError('這個 token 沒有寫入權限')
        if self.mode == 'live' and self.branch != r.get('default_branch'):
            raise ArenaError('正式模式只能交到預設分支')
        if self.mode == 'test' and self.branch == r.get('default_branch'):
            raise ArenaError('測試模式不能寫預設分支')
        if self.api('GET', '/branches/' + urllib.parse.quote(self.branch, safe='')).get('name') != self.branch:
            raise ArenaError('分支不符')
        return path

    def _rel(self, path):
        return '/contents/' + urllib.parse.quote(path)

    def read(self, path):
        try:
            d = self.api('GET', f'{self._rel(path)}?ref={urllib.parse.quote(self.branch, safe="")}')
        except HttpError as e:
            if e.code == 404:
                return None
            raise
        return d['sha']

    def owned(self, path, nonce, sha):
        """檔案內容是這次送的、只有一個 commit、而且那個 commit 帶著這次的編號，才算自己交的。"""
        q = urllib.parse.quote
        cs = self.api('GET', f'/commits?path={q(path, safe="")}&sha={q(self.branch, safe="")}&per_page=5')
        if len(cs) == 1 and nonce in cs[0]['commit']['message'] and self.read(path) == sha:
            return cs[0]
        return None

    def _record(self, key, r):
        with self.rec_lock:
            rec = load_json(self.receipts, {}); rec[key] = r; save_json(self.receipts, rec)

    def _put(self, path, body, version, day, run):
        """寫入前最後一關：排到自己之後，再看一次停用開關和截止時間，中間不做別的事。"""
        with self.put_lock:                                        # 同一分支同時寫會互相衝突，所以一次一個；每次最多 10 秒
            left = self.seconds_left(version, day, run)
            self._alive()
            self.api('PUT', self._rel(path), body, timeout=max(1, min(10, left)))

    def submit(self, ai, version, text, day, run='', tries=4):
        path = self.path(ai, version, day, run)
        with self.locks[ai]:
            sf = None if run else stock_futures_list(self.sf_list) if self.sf_list else {}
            if sf is None and not run and parse_plan(text)['個股期']:
                raise ArenaError('沒有期交所股期清單，無法確認個股期資格')
            bad = validate_plan(text, ai, version, day, sf)
            if bad:
                raise ArenaError('作業不合格：' + '；'.join(bad))
            key = f'{day}{run}/{ai}/v{version}'
            old = load_json(self.receipts, {}).get(key) or {}
            if old.get('state') == 'done':
                raise ArenaError(f'{key} 已經交過，不重複提交')
            for i in range(tries):
                try:
                    self.preflight(ai, version, day, run)
                except ArenaError:                                 # 不能再寫了，但先確認上一次是不是其實寫成功（只讀）
                    c = old.get('nonce') and self.owned(path, old['nonce'], old['sha'])
                    if c:
                        return self._done(key, old, c, version, day, run)
                    raise
                cur = self.read(path)
                if cur is not None:
                    c = old.get('nonce') and self.owned(path, old['nonce'], old['sha'])
                    if c:                                          # 上次其實寫進去了，只是沒收到回應
                        return self._done(key, old, c, version, day, run)
                    raise ArenaError(f'{path} 已經存在而且不是這次交的，不覆蓋')
                nonce = os.urandom(16).hex()
                old = dict(state='pending', path=path, ai=ai, version=version, branch=self.branch, nonce=nonce, sha=blob_sha(text))
                self._record(key, old)                             # 先記下編號再送，當機後才查得出是不是自己的
                body = {'message': f'{"[測試] " if self.mode == "test" else ""}{AIS[ai]} 第{"一二"[version - 1]}版：{path}\n\narena-bridge: {nonce}',
                        'content': base64.b64encode(text.encode()).decode(), 'branch': self.branch}
                try:
                    self._put(path, body, version, day, run)
                except HttpError as e:
                    if e.code not in (409, 422, 429) and e.code < 500:
                        raise
                    self.log('warn', 'submit_retry', path=path, error=str(e))
                except ArenaError as e:
                    self.log('warn', 'submit_retry', path=path, error=str(e))
                for k in range(3):                                 # 只有讀，不受截止時間影響
                    c = self.owned(path, nonce, old['sha'])
                    if c:
                        return self._done(key, old, c, version, day, run)
                    if self.read(path) is None and k:
                        break
                    self.sleep(1 + k)
            raise ArenaError(f'{path} 沒有交成功')

    def _done(self, key, old, c, version, day, run):
        t = datetime.fromisoformat(c['commit']['committer']['date'].replace('Z', '+00:00')).astimezone(TW)
        late = not run and t > datetime.combine(day, datetime.strptime(WINDOWS[version][1], '%H:%M').time(), TW)
        r = dict(old, state='done', commit=c['sha'], committed_at=t.isoformat(timespec='seconds'), late=late, verified=True)
        self._record(key, r)
        with self.rec_lock, open(os.path.join(os.path.dirname(self.receipts), 'submissions.jsonl'), 'a', encoding='utf-8') as f:
            f.write(json.dumps(dict(r, mode=self.mode), ensure_ascii=False) + '\n')
        self.log('error' if late else 'info', 'submitted_late' if late else 'submitted', **r)
        return r


# ---------------- 四家 AI ----------------
def ask_ai(ai, cfg, prompt, fetch=http_json):
    c, guard = cfg['ais'][ai], cfg.get('_guard')                  # guard：每次真的送出前（含重試）重查行情授權
    send = fetch if guard is None else lambda *a, **k: fetch(*a, before=guard, **k)
    if ai != 'gemini' and not c.get('allow_paid'):
        raise ArenaError(f'{AIS[ai]} 要付費 API，主辦人還沒同意（allow_paid=false）')
    key = os.environ.get(KEY_ENV[ai], '').strip()
    if not key:
        raise ArenaError(f'沒有設定 {KEY_ENV[ai]}')
    m, msg = c['model'], [{'role': 'user', 'content': prompt}]
    if ai == 'gemini':
        d = send(f'https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent', {'x-goog-api-key': key},
                  {'contents': [{'parts': [{'text': prompt}]}], 'generationConfig': {'maxOutputTokens': 8192}}, timeout=120)
        return ''.join(p.get('text', '') for p in d['candidates'][0]['content']['parts'] if not p.get('thought'))
    if ai == 'gpt':
        d = send('https://api.openai.com/v1/responses', {'Authorization': 'Bearer ' + key},
                  {'model': m, 'input': prompt, 'max_output_tokens': 8192, 'store': False}, timeout=120)
        return ''.join(x.get('text', '') for o in d['output'] if o.get('type') == 'message'
                       for x in o.get('content', []) if x.get('type') == 'output_text')
    if ai == 'muse':
        d = send('https://api.meta.ai/v1/chat/completions', {'Authorization': 'Bearer ' + key},
                  {'model': m, 'messages': msg, 'max_completion_tokens': 8192}, timeout=120)
        return d['choices'][0]['message']['content']
    d = send('https://api.anthropic.com/v1/messages', {'x-api-key': key, 'anthropic-version': '2023-06-01'},
              {'model': m, 'max_tokens': 8192, 'messages': msg}, timeout=120)
    return ''.join(p.get('text', '') for p in d['content'] if p.get('type') == 'text')


NO_DATA = ('行情授權還沒確認，所以這裡不提供行情。請自己查最新的公開資料並寫明來源和時間；查不到的一律寫「待確認」，不可以自己編。'
           '微台不可以用大台或小台的價格代替。')


def safe_own(text):
    """行情沒授權時，第一版只送代號、方向、規格。停損、T1、T2 等價格，以及進場條件、理由、
    昨收資料等文字都不送；完整的第一版只留在本機。"""
    L = []
    for s, items in parse_plan(text).items():
        L.append(f'{s}: ' + ('' if items else '無'))
        for it in items:
            code = re.match(r'[0-9]{4,6}(?!\d)', it.get('代號', ''))
            row = {'代號': code[0] if code else '', '方向': {1: '多', -1: '空'}.get(side_of(it.get('方向') or it.get('動作')), ''),
                   '規格': it.get('規格') if it.get('規格') in ('一般', '小型') else ''}
            L.append('  - ' + '，'.join(f'{k}: {v}' for k, v in row.items() if v))
    return '\n'.join(L)


def make_prompt(ai, version, day, rules, snap, own='', extra=(), review=''):
    """snap 是 None：不放任何行情（包括價格、K 線、海外指數）。"""
    s = [rules, f'\n---\n你是 {AIS[ai]}，今天是 {day.isoformat()}。請寫第{"一" if version == 1 else "二"}版，只輸出作業本文，不要加說明。',
         '行情只能用下面的快照，不可以自己編；status 不是 fresh 就不能當成即時價，查不到的寫「待確認」。'
         '微台只能看 TMF；TMF 沒資料時寫待確認，不可以用 TX 代替。昨收資料要寫快照編號和時間。',
         f'共用行情快照（四家相同）：\n{json.dumps(snap, ensure_ascii=False)}']
    if snap is None:
        s[2:], extra = [NO_DATA], ()
        own = own and safe_own(own) + '\n（行情授權沒開，所以只列出這些欄位；價格和條件沒有附上，不可以自己猜第一版寫了多少。）'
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
        self.cal = market.cal if market else Calendar(os.path.join(cfg['data_dir'], 'holidays.json'), cfg.get('extra_closed', ()), log=log, clock=clock)
        self.market = market or Market(cfg, self.cal, log, clock=clock)
        self.sub = sub or Submitter(cfg, log, clock=clock)
        self.state_path = os.path.join(cfg['data_dir'], 'state_%s.json' % self.sub.mode)
        self.next_try, self.said, self.busy = {}, set(), {}
        self.snap_lock, self.state_lock = threading.Lock(), threading.Lock()
        self.patience = 2                                         # 每輪最多等各家幾秒；沒做完的留在背景，不擋別家

    def dir(self, day, *p):
        return os.path.join(self.cfg['data_dir'], day.isoformat(), *p)

    def once(self, key, level, event, **kw):
        if key not in self.said:
            self.said.add(key); self.log(level, event, **kw)

    def share(self):
        """現在可不可以把行情給外部 AI。每次都重讀設定檔，所以執行中改成 false 也會立刻生效；讀不到就當成不可以。"""
        if self.cfg.get('allow_ai_market_data') is not True:
            return False
        p = self.cfg.get('_path')
        return True if not p else (load_json(p, None) or {}).get('allow_ai_market_data') is True

    def prompt(self, ai, version, day, own):
        """回傳 (提示詞, 有沒有含行情)。沒授權時一律重新產生，絕不讀以前存的檔案，並把舊檔蓋掉。"""
        base = self.dir(day, f'{ai}_v{version}'); path, meta = base + '_prompt.md', base + '_prompt.json'
        os.makedirs(self.dir(day), exist_ok=True)
        snap, shared = self.frozen(version, day), self.share()
        if shared and load_json(meta, {}).get('market_data') is True:
            try:
                with open(path, encoding='utf-8') as f:
                    return f.read(), True
            except OSError:
                pass
        text = make_prompt(ai, version, day, self.rules(), snap if shared else None, own, self.market.extra(own) if own and shared else ())
        if not shared and '內容含有原始行情' in leak_check(text):
            raise ArenaError('提示詞含有原始行情，但行情授權沒開，不送出')
        try:
            with open(path, encoding='utf-8') as f:
                same = f.read() == text
        except OSError:
            same = False
        if not same:
            with open(path, 'w', encoding='utf-8') as f:
                f.write(text)
        save_json(meta, {'market_data': shared, 'sha256': digest(text)})
        return text, shared

    def rules(self):
        with open(self.cfg['rules_file'], encoding='utf-8') as f:
            return f.read()

    def frozen(self, version, day):
        """同一天同一版只有一份快照；重開程式也沿用，四家才會一致。"""
        with self.snap_lock:
            p = self.dir(day, f'v{version}_snapshot.json')
            s = load_json(p, None)
            if not s:
                s = self.market.latest()
                if version == 2 and not any(q['id'] == 'TX' and q['usable'] for q in s['quotes']):
                    raise ArenaError('大台沒有即時且完整的行情（臨時休市、斷線或缺資料），不交第二版')
                save_json(p, s)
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
        prompt, has_data = self.prompt(ai, version, day, own)
        if self.cfg['ais'][ai]['mode'] == 'api':
            if os.path.exists(base + '.md'):                      # 已經產生過、只差交出去：不重問、不換答案
                with open(base + '.md', encoding='utf-8') as f:
                    text = f.read()
            else:
                if has_data and not self.share():                 # 產生之後授權被關掉：換成不含行情的
                    prompt, has_data = self.prompt(ai, version, day, own)

                def guard():
                    if has_data and not self.share():
                        raise ArenaError('行情授權已關閉，這份含行情的提示詞不送出')
                text = clean_reply(self.ask(ai, dict(self.cfg, _guard=guard), prompt))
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
        with open(base + '.md', 'w', encoding='utf-8') as f:
            f.write(text)
        return self.sub.submit(ai, version, text, day)

    def mark(self, day, k, r):
        with self.state_lock:
            st = load_json(self.state_path, {}); st.setdefault(day.isoformat(), {})[k] = r; save_json(self.state_path, st)

    def start_job(self, ai, ver, day):
        """每家一條執行緒。逾時或當掉只影響自己；上一次還沒結束就不重複開。"""
        k = f'{ai}_v{ver}'

        def work():
            try:
                r = self.job(ai, ver, day)
                if r:
                    self.mark(day, k, r)
            except Exception as e:
                self.next_try[k] = time.time() + 45
                self.log('error', 'job_failed', job=k, error=redact(e)[:300])
        old = self.busy.get(k)
        if old and old.is_alive():
            return None
        self.busy[k] = threading.Thread(target=work, daemon=True, name=k); self.busy[k].start()
        return self.busy[k]

    def tick(self):
        if os.path.exists(self.sub.stop_file):
            self.once('off', 'warn', 'disabled')
            return
        self.said.discard('off')
        now = self.clock(); day, hm = now.date(), now.strftime('%H:%M')
        td = self.cal.is_trading_day(day)
        if td is not True:
            self.once((day, td), 'info' if td is False else 'error', 'market_closed' if td is False else 'calendar_unknown', day=day.isoformat())
            return
        done = load_json(self.state_path, {}).get(day.isoformat(), {})
        ver = 1 if V1_OPEN <= hm < V1_END else 2 if V2_OPEN <= hm < V2_END else 0
        jobs = [self.start_job(ai, ver, day) for ai in (self.cfg['ais'] if ver else ())
                if self.cfg['ais'][ai]['mode'] != 'off' and f'{ai}_v{ver}' not in done and time.time() >= self.next_try.get(f'{ai}_v{ver}', 0)]
        until = time.time() + self.patience
        for j in filter(None, jobs):
            j.join(max(0, until - time.time()))
        done = load_json(self.state_path, {}).get(day.isoformat(), {})
        for v, end in ((1, V1_END), (2, V2_END)):
            if hm >= end:
                for ai, c in self.cfg['ais'].items():
                    if c['mode'] != 'off' and f'{ai}_v{v}' not in done:
                        self.once((day, ai, v), 'error', 'deadline_missed', job=f'{ai}_v{v}')
        if hm >= SETTLE_AT and 'settle' not in done and time.time() >= self.next_try.get('settle', 0):
            try:
                import arena_settle
                r = arena_settle.run_day(self, day)
                # 資料不完整就每 5 分鐘重試；只差期交所日報可以等久一點。最後仍不完整就留「不能結算」
                if r['ready'] or hm >= (SETTLE_LAST if r['waiting'] else SETTLE_GIVE_UP):
                    self.mark(day, 'settle', r)
                else:
                    self.next_try['settle'] = time.time() + 300
            except Exception as e:
                self.next_try['settle'] = time.time() + 300
                self.log('error', 'settle_failed', error=redact(e)[:300])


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
def scoped(cfg, mode):
    """測試和正式的快照、作業、收據、狀態、紀錄放在完全不同的資料夾。"""
    root = cfg.get('_roots') or {k: cfg[k] for k in ('data_dir', 'inbox_dir')}
    return dict(cfg, _roots=root, github=dict(cfg['github'], mode=mode), **{k: os.path.join(v, mode) for k, v in root.items()})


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
    if re.search(r'"[^"]*(api_?key|token|secret|password)[^"]*"\s*:\s*"[^"]', json.dumps(cfg), re.I):
        raise ArenaError('設定檔不能放金鑰，請改用環境變數')
    if cfg['github'].get('mode') not in ('test', 'live'):
        raise ArenaError('github.mode 只能是 test 或 live')
    return scoped(dict(cfg, _path=os.path.abspath(path)), cfg['github']['mode'])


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
    return ('修改紀錄:\n- 隔離測試 / 保留 / 驗證第二版另存新檔\n' if version == 2 else '') + t


def submit_test(cfg, log, sub=None):
    cfg = scoped(cfg, 'test')                                     # 不論設定檔怎麼寫，這個指令只寫測試路徑
    sub = sub or Submitter(cfg, log)
    if sub.mode != 'test':
        raise ArenaError('這個指令只能用測試模式')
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
    codes = {'trial-code': 2, 'verify-code': 2, 'approve-code': 4}
    if cmd not in {'probe', 'snapshot', 'submit-test', 'run', 'settle', 'disable', 'enable', 'confirm-settle'} | set(codes) or len(argv) != codes.get(cmd, 2 if cmd == 'confirm-settle' else len(argv)):
        print(__doc__); return 2
    cfg = load_config(os.environ.get('ARENA_CONFIG'))
    if cmd == 'submit-test':
        cfg = scoped(cfg, 'test')
    log = Log(os.path.join(cfg['data_dir'], 'logs'))
    stop = os.path.join(cfg['feed_dir'], 'DISABLED')
    if cmd in ('disable', 'enable'):
        if cmd == 'disable':
            save_json(stop, {'at': now_tw().isoformat(timespec='seconds')})
        elif os.path.exists(stop):
            os.remove(stop)
        print('橋接已停用' if cmd == 'disable' else '橋接已啟用'); return 0
    if cmd in codes:
        code = argv[1].strip().upper()
        if not re.fullmatch(r'[A-Z0-9]{3,12}', code):
            raise ArenaError('代碼格式不對')
        if cmd == 'trial-code':
            save_json(os.path.join(cfg['feed_dir'], 'trial.json'), {'code': code})
            print(f'已登記 {code}。看盤程式會在日盤、夜盤都沒有交易時試一次，結果在 trials.json')
            return 0
        if cmd == 'verify-code':
            r = verify_code(cfg, code)
        else:
            r = approve_code(cfg, code, argv[2], argv[3], Calendar(os.path.join(cfg['data_dir'], 'holidays.json'), cfg.get('extra_closed', ()), log=log))
        print(json.dumps(r, ensure_ascii=False, indent=1))
        return 0
    if cmd == 'confirm-settle':
        import arena_settle
        print(arena_settle.confirm(cfg, date.fromisoformat(argv[1]))); return 0
    if cmd == 'submit-test':
        r = submit_test(cfg, log)
        print(f'通過：{len(r)} 次提交都回讀一致'); return 0
    r = Runner(cfg, log)
    if cmd == 'probe':
        return 0 if probe(r.market) else 1
    if cmd == 'snapshot':
        print(r.market.build()['snapshot_id']); return 0
    if cmd == 'settle':
        import arena_settle
        print(arena_settle.run_day(r, date.fromisoformat(argv[1]) if len(argv) > 1 else now_tw().date())); return 0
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
