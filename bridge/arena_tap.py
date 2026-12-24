# -*- coding: utf-8 -*-
"""群益報價旁路（放在看盤程式資料夾，由 watch_tx.py 載入）。只抄報價：不下單、不連網、不改看盤狀態。

隔離方式
- 看盤主執行緒只做「放進佇列」和「讀記憶體」，不讀寫檔案、不等鎖；整理和存檔都在自己的背景執行緒。
- 看盤程式自己的名單永遠排在前面；旁路只用剩下的位置。
- 含有旁路商品的訂閱失敗時，立刻改訂「看盤程式最新的名單＋已經成功過的旁路商品」；再失敗就只訂看盤程式最新的名單。
- 只訂白名單內、主辦人核准的代碼；未知代碼只有在日盤和夜盤都沒有交易時，由人工指定才會試。
- 停用：在 arena_feed 放一個叫 DISABLED 的檔案（或 python arena_bridge.py disable）。連續出錯也會自己停用。
"""
import collections, json, os, threading, time
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
FEED = os.path.join(HERE, 'arena_feed')
TW = timezone(timedelta(hours=8))
PAGE_MAX, MAX_EXTRA = 95, 20
SILENT = 20                            # 這個商品自己隔超過幾秒才有更新、累計量又變了＝不知道哪一分鐘成交
TRIAL_SEC, HOLD_SEC, KEEP_SEC = 120, 60, 36 * 3600
QUEUE_MAX, MAX_ERR = 50000, 5
now_fn = time.time

_dq = collections.deque()
_lock = threading.Lock()               # 只有背景執行緒和測試會用，主執行緒不碰
_q, _bars, _cbad, _since = {}, {}, {}, {}
_s = {}


def _reset():
    _dq.clear()
    for d in (_q, _bars, _cbad, _since):
        d.clear()
    _s.clear()
    _s.update(started=False, off=False, codes=(), trial=None, trial_t0=0.0, trial_done='', banned=frozenset(), good=frozenset(), fails=0, solo=False, hold=0.0,
              last=None, overflow=False, errs=0, err='')


_reset()


def _path(n):
    return os.path.join(FEED, n)


def _load(n, d):
    try:
        with open(_path(n), encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return d


def _save(n, obj):
    os.makedirs(FEED, exist_ok=True)
    tmp = _path(n + '.tmp')
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, _path(n))


def trial_window(now):
    """日盤 08:45–13:45、夜盤 15:00–05:00 都不能試；前後再留緩衝。"""
    d = datetime.fromtimestamp(now, TW); hm = d.strftime('%H:%M')
    if d.weekday() == 6 or (d.weekday() == 5 and hm >= '05:10'):
        return True
    return '05:10' <= hm < '08:20' or '13:50' <= hm < '14:50'


def session_start(ts):
    """ts 之前最近一次開盤（日盤 08:45、夜盤 15:00）。"""
    d = datetime.fromtimestamp(ts, TW); m = d.hour * 60 + d.minute
    day0 = d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    return day0 + (900 if m >= 900 else 525 if m >= 525 else 900 - 1440) * 60


# ---------------- 看盤主執行緒呼叫的（不碰檔案、不等鎖、不丟例外） ----------------
def start():
    if not _s['started']:
        _s['started'] = True
        threading.Thread(target=_loop, daemon=True, name='arena_tap').start()


def on_quote(s, d):
    try:
        if _s['off']:
            return
        if len(_dq) >= QUEUE_MAX:
            _s['overflow'] = True
            return
        g = lambda k: (getattr(s, k, 0) or 0) / d
        _dq.append((now_fn(), s.bstrStockNo, s.bstrStockName or '', s.nClose / d, s.nTQty or 0, bool(getattr(s, 'nSimulate', 0)),
                    g('nRef'), g('nOpen'), g('nHigh'), g('nLow'), g('nBid'), g('nAsk'), getattr(s, 'nTradingDay', 0) or 0))
    except Exception as e:
        _s['err'] = str(e)[:80]


def merge(want, p1):
    """看盤程式要訂的名單 → 加上旁路商品。原名單的內容和順序不變。"""
    try:
        start()
        now, sent = now_fn(), set(p1.get('sent', ()))
        if sent - set(want):                                      # 目前有旁路商品訂閱成功＝這些代碼是好的
            _s['good'] |= sent; _s['fails'] = 0
        if _s['off'] or now < _s['hold'] or p1.get('bad') == ','.join(want):
            return want
        ex = list(_s['codes'])
        if _s['trial'] and trial_window(now):
            _s['trial_t0'] = _s['trial_t0'] or now
            ex = [c for c in ex if c in p1.get('sent', ())] + [_s['trial']]
        ex = [c for c in dict.fromkeys(ex) if c not in want and c not in _s['banned']][:MAX_EXTRA]
        if _s['solo']:                                            # 上次一起加失敗：沒成功過的一次只加一個，才知道是誰的問題
            new = [c for c in ex if c not in _s['good'] and c not in sent]
            ex = [c for c in ex if c not in new[1:]]
        return list(want) + ex[:max(0, PAGE_MAX - len(want))]
    except Exception as e:
        _s['err'] = str(e)[:80]
        return want


def recover(request, p1, want, base):
    """訂閱失敗。優先順序：
    1. 看盤程式「最新」的名單＋已經成功過的旁路商品（原名單沒變時，就是上一份成功的完整名單）
    2. 只有看盤程式最新的名單
    成功就更新 p1 並回 True；名單裡沒有旁路商品、或兩種都失敗，回 False，走看盤程式原本的處理。"""
    try:
        extra = [c for c in want if c not in base]
        if not extra:
            return False
        ok = [c for c in extra if c in _s['good'] or c in p1['sent']]
        new = [c for c in extra if c not in ok]
        for keep in ([ok] if ok and new else []) + [[]]:
            now = list(base) + keep
            if request(now) != 0:
                continue
            p1.update(sent=now, bad='', tries=0)
            if len(new) == 1 or (new and _s['solo']):             # 只差這一個就不行＝它的問題；直到重開程式或白名單改變
                _s['banned'] |= frozenset(new); _s['err'] = '代碼被退回，已停用：' + ','.join(new)
                if _s['trial'] in new:
                    _s['trial_done'] = 'rejected'
            elif new:
                _s['solo'] = True; _s['err'] = '有代碼被退回，改成一次試一個'
            if ok and not keep:                                   # 成功過的也加不回去：先停一下，連續 3 次就停用
                _s['fails'] += 1; _s['hold'] = now_fn() + HOLD_SEC
                if _s['fails'] >= 3:
                    _s['banned'] |= frozenset(ok); _s['err'] = '連續 3 次訂閱失敗，已停用：' + ','.join(ok)
            return True
        _s['hold'] = now_fn() + HOLD_SEC; _s['err'] = '訂閱失敗，暫停旁路商品'     # 連原本的名單都不行：不是旁路的問題
        return False
    except Exception as e:
        _s['err'] = str(e)[:80]
        return False


# ---------------- 背景執行緒 ----------------
def _config():
    """讀停用開關、白名單、人工指定的試訂代碼。"""
    off = os.path.exists(_path('DISABLED'))
    wl = _load('whitelist.json', {}) or {}
    today = datetime.fromtimestamp(now_fn(), TW).date().isoformat()
    codes = tuple(e['code'] for e in wl.get('contracts') or [] if e.get('approved') is True and str(e.get('code', '')).isalnum()
                  and e.get('last_trading_day', '') >= today)
    if codes != _s['codes']:
        _s['codes'] = codes; _s['banned'] = frozenset(); _s['solo'] = False; _s['fails'] = 0
    t = (_load('trial.json', {}) or {}).get('code')
    t = t if isinstance(t, str) and t.isalnum() else None
    if t != _s['trial']:
        _s.update(trial=t, trial_t0=0.0, trial_done='')
    if _s['errs'] >= MAX_ERR:
        off = True
    if off:
        _dq.clear()
    elif _s['off']:
        _s['last'] = None                                        # 重新啟用：之前那段不算有收到
    _s['off'] = off


def _pos(v):
    return v if v and v > 0 else None


def _event(ev):
    """只用這個商品自己的更新判斷。別的商品有沒有在動，不能證明這個商品的資料完整。"""
    ts, code, name, last, vol, sim, ref, op, hi, lo, bid, ask, tday = ev
    m = int(ts // 60) * 60
    if _s['last'] is None:
        _q.clear(); _since.clear()
    _s['last'] = max(ts, _s['last'] or 0)
    p = _q.get(code)
    if sim or last <= 0:                                          # 試撮：只當作這個商品有連線，不當成交
        if p:
            p['received_at'] = ts
        return
    traded = p['trade_at'] if p else None
    if p is None:
        _since[code] = ts
    else:
        s0 = session_start(ts)
        reset = vol < p['volume'] or s0 > p['received_at']        # 新的一盤，累計量重新起算
        seen = max(p['received_at'], s0) if reset else p['received_at']
        if vol > 0 if reset else vol != p['volume']:
            m0 = int(seen // 60) * 60
            if ts - seen > SILENT and m0 != m:                    # 隔太久才看到量變了：成交可能在中間任何一分鐘
                _cbad.setdefault(code, set()).update(range(max(m0, m - 86400), m + 60, 60))
            traded = ts
            h = max(last, hi) if not reset and hi and p['high'] and hi > p['high'] else last
            l = min(last, lo) if not reset and lo and p['low'] and lo < p['low'] else last
            add = vol if vol < p['volume'] else vol - p['volume']
            b = _bars.setdefault(code, {}).get(m)
            if b is None:
                _bars[code][m] = [m, last, h, l, last, add]
            else:
                b[2] = max(b[2], h); b[3] = min(b[3], l); b[4] = last; b[5] += add
    _q[code] = dict(code=code, name=name, last=last, ref=_pos(ref), open=_pos(op), high=_pos(hi), low=_pos(lo), bid=_pos(bid),
                    ask=_pos(ask), volume=vol, trade_at=traded, received_at=ts,
                    quoted_at=ts, trading_day=tday)


def drain():
    with _lock:
        if _s['overflow']:
            _s['overflow'] = False; _dq.clear(); _s['last'] = None; _s['err'] = '佇列滿了，重新開始記錄'
        while _dq:
            _event(_dq.popleft())
        cut = now_fn() - KEEP_SEC
        for d in list(_bars.values()):
            for t in [t for t in d if t < cut]:
                del d[t]
        for d in _cbad.values():
            d.difference_update([t for t in d if t < cut])


def cover(code, since):
    """這個商品自己確定資料完整的分鐘（不論有沒有成交）。只算到它自己最後一次更新；之後的還不能證明。
    第一次收到的那一分鐘、成交時間不明的、還沒走完的都不算。"""
    if code not in _since or code not in _q:
        return []
    t, end = max(int(_since[code] // 60) * 60 + 60, int(since // 60) * 60), _q[code]['received_at']
    bad, out = _cbad.get(code, ()), []
    while t + 60 <= end:
        if t not in bad:
            out.append(t)
        t += 60
    return out


def dump(hours=7):
    now = now_fn(); cut = now - hours * 3600
    with _lock:
        return {'written_at': now, 'off': _s['off'], 'err': _s['err'], 'feed_at': _s['last'],
                'quotes': {c: dict(q, cover=cover(c, cut),
                                   bars=[list(b) for t, b in sorted(_bars.get(c, {}).items()) if t >= cut]) for c, q in _q.items()}}


def _trial_quote(c):
    """這次試訂開始之後、同一天才收到的正式報價。以前留下的、試撮的、交易日不對的都不算。"""
    q, t0 = _q.get(c), _s['trial_t0']
    day = lambda x: datetime.fromtimestamp(x, TW).strftime('%Y%m%d')
    if not q or not t0 or q['quoted_at'] < t0 or day(q['quoted_at']) != day(t0):
        return None
    if q['trading_day'] and str(q['trading_day']) != day(t0):     # 群益有給交易日就要相符；沒給的話，之後靠當天日報比對
        return None
    return dict(q)


def _trial():
    """試訂到報價就把當下的開高低收量存下來，之後和期交所官方日報比對。"""
    c = _s['trial']
    if not c:
        return
    q = None if _s['trial_done'] == 'rejected' else _trial_quote(c)
    if not q and _s['trial_done'] != 'rejected' and not (_s['trial_t0'] and now_fn() - _s['trial_t0'] > TRIAL_SEC):
        return
    res = _load('trials.json', {})
    res[c] = dict(at=q['quoted_at'] if q else now_fn(), started_at=_s['trial_t0'], quote=q or {},
                  result='captured' if q else _s['trial_done'] or 'no_quote')
    _save('trials.json', res)
    try:
        os.remove(_path('trial.json'))
    except OSError:
        pass
    _s.update(trial=None, trial_t0=0.0, trial_done='')


def _loop():
    last_out = last_cfg = 0.0
    while True:
        time.sleep(0.5)
        try:
            now = now_fn()
            if now - last_cfg >= 2:
                last_cfg = now; _config()
            if _s['off']:
                continue
            drain(); _trial()
            if now - last_out >= 2:
                last_out = now; _save('quotes.json', dump())
            _s['errs'] = 0
        except PermissionError:
            pass                                                  # Windows：對方正在讀檔，下一輪再寫
        except Exception as e:
            _s['errs'] += 1; _s['err'] = str(e)[:80]
