# -*- coding: utf-8 -*-
"""群益報價旁路（放在看盤程式資料夾，由 watch_tx.py 載入）。只抄報價：不下單、不連網、不改看盤狀態。

隔離方式
- 看盤主執行緒只做「放進佇列」和「讀記憶體」，不讀寫檔案、不等鎖；整理和存檔都在自己的背景執行緒。
- 看盤程式自己的名單永遠排在前面；旁路只用剩下的位置。
- 含有旁路商品的訂閱失敗時，立刻重訂上一份成功的完整名單。
- 只訂白名單內、主辦人核准的代碼；未知代碼只有在日盤和夜盤都沒有交易時，由人工指定才會試。
- 停用：在 arena_feed 放一個叫 DISABLED 的檔案（或 python arena_bridge.py disable）。連續出錯也會自己停用。
"""
import collections, json, os, threading, time
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
FEED = os.path.join(HERE, 'arena_feed')
TW = timezone(timedelta(hours=8))
PAGE_MAX, MAX_EXTRA = 95, 20
SILENT = 20                            # 一分鐘內超過幾秒完全沒有任何報價＝那一分鐘算中斷
TRIAL_SEC, HOLD_SEC, KEEP_SEC = 120, 60, 36 * 3600
QUEUE_MAX, MAX_ERR = 50000, 5
now_fn = time.time

_dq = collections.deque()
_lock = threading.Lock()               # 只有背景執行緒和測試會用，主執行緒不碰
_q, _bars, _bad, _cbad, _since = {}, {}, set(), {}, {}
_s = {}


def _reset():
    _dq.clear()
    for d in (_q, _bars, _bad, _cbad, _since):
        d.clear()
    _s.clear()
    _s.update(started=False, off=False, codes=(), trial=None, trial_t0=0.0, trial_done='', banned=frozenset(), good=frozenset(), fails=0, hold=0.0,
              first=None, last=None, overflow=False, errs=0, err='')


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


def day_session(ts):
    d = datetime.fromtimestamp(ts, TW)
    return d.weekday() < 5 and 525 <= d.hour * 60 + d.minute < 825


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
                    g('nRef'), g('nOpen'), g('nHigh'), g('nLow'), g('nBid'), g('nAsk')))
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
        return list(want) + ex[:max(0, PAGE_MAX - len(want))]
    except Exception as e:
        _s['err'] = str(e)[:80]
        return want


def recover(request, p1, want, base):
    """訂閱失敗。名單裡有旁路商品就由旁路負責：恢復上一份成功的完整名單，成功回 True。
    沒有旁路商品，或恢復也失敗，回 False，走看盤程式原本的處理。"""
    try:
        extra = [c for c in want if c not in base]
        if not extra:
            return False
        new = [c for c in extra if c not in p1['sent'] and c not in _s['good']]
        _s['fails'] += 1
        if (new and set(base) <= set(p1['sent'])) or _s['fails'] >= 3:
            bad = new or extra                                    # 只多了沒成功過的代碼＝就是它；連續 3 次失敗也全部停用
            _s['banned'] |= frozenset(bad); _s['fails'] = 0       # 直到重開程式或白名單改變
            _s['err'] = '代碼被退回，已停用：' + ','.join(bad)
            if _s['trial'] in bad:
                _s['trial_done'] = 'rejected'
        else:                                                     # 分不出是誰的問題（例如剛重新連線）：先讓看盤程式的名單單獨訂
            _s['hold'] = now_fn() + HOLD_SEC; _s['err'] = '訂閱被退回，暫停旁路商品'
        return request(list(p1['sent'])) == 0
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
        _s['codes'] = codes; _s['banned'] = frozenset()
    t = (_load('trial.json', {}) or {}).get('code')
    t = t if isinstance(t, str) and t.isalnum() else None
    if t != _s['trial']:
        _s.update(trial=t, trial_t0=0.0, trial_done='')
    if _s['errs'] >= MAX_ERR:
        off = True
    if off:
        _dq.clear()
    elif _s['off']:
        _s['last'] = None; _s['first'] = None                    # 重新啟用：之前那段不算有收到
    _s['off'] = off


def _pos(v):
    return v if v and v > 0 else None


def _event(ev):
    ts, code, name, last, vol, sim, ref, op, hi, lo, bid, ask = ev
    m, prev = int(ts // 60) * 60, _s['last']
    broke = prev is not None and ts - prev > SILENT
    if prev is None:
        _s['first'] = ts; _q.clear(); _since.clear()
    elif broke:
        t = max(int(prev // 60) * 60, m - 86400)
        while t <= m:
            if min(ts, t + 60) - max(prev, t) > SILENT:
                _bad.add(t)
            t += 60
        for p in _q.values():
            p['resync'] = day_session(prev)
    _s['last'] = max(ts, prev or 0)
    if sim or last <= 0:                                          # 試撮：只當作有連線，不當成交
        return
    p = _q.get(code)
    traded = p['trade_at'] if p else None
    if p is None:
        _since[code] = ts
    elif vol != p['volume']:
        reset = vol < p['volume']                                 # 新的一盤，累計量重新起算
        if p.get('resync') and not reset:
            _cbad.setdefault(code, set()).add(m)                  # 中斷期間的量混在裡面，這分鐘不可靠
        traded = ts
        h = max(last, hi) if not reset and hi and p['high'] and hi > p['high'] else last
        l = min(last, lo) if not reset and lo and p['low'] and lo < p['low'] else last
        b = _bars.setdefault(code, {}).get(m)
        if b is None:
            _bars[code][m] = [m, last, h, l, last, vol - (0 if reset else p['volume'])]
        else:
            b[2] = max(b[2], h); b[3] = min(b[3], l); b[4] = last; b[5] += vol - (0 if reset else p['volume'])
    _q[code] = dict(code=code, name=name, last=last, ref=_pos(ref), open=_pos(op), high=_pos(hi), low=_pos(lo), bid=_pos(bid),
                    ask=_pos(ask), volume=vol, trade_at=traded, received_at=ts)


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
        _bad.difference_update([t for t in _bad if t < cut])


def cover(code, since):
    """完整收到資料的分鐘（不論有沒有成交）。開始那一分鐘、中斷的、還沒走完的都不算。"""
    if _s['first'] is None or code not in _since:
        return []
    t = max(int(max(_s['first'], _since[code]) // 60) * 60 + 60, int(since // 60) * 60)
    bad, out = _bad | _cbad.get(code, set()), []
    while t + 60 <= _s['last']:
        if t not in bad:
            out.append(t)
        t += 60
    return out


def dump(hours=7):
    now = now_fn(); cut = now - hours * 3600
    with _lock:
        return {'written_at': now, 'off': _s['off'], 'err': _s['err'], 'feed_at': _s['last'],
                'quotes': {c: dict({k: v for k, v in q.items() if k != 'resync'}, cover=cover(c, cut),
                                   bars=[list(b) for t, b in sorted(_bars.get(c, {}).items()) if t >= cut]) for c, q in _q.items()}}


def _trial():
    """試訂到報價就把當下的開高低收量存下來，之後和期交所官方日報比對。"""
    c = _s['trial']
    if not c or _s['trial_done'] == 'saved':
        return
    q = _q.get(c)
    if q and _s['trial_t0']:
        _s['trial_done'] = 'saved'
    elif _s['trial_done'] != 'rejected' and not (_s['trial_t0'] and now_fn() - _s['trial_t0'] > TRIAL_SEC):
        return
    res = _load('trials.json', {})
    res[c] = dict(at=now_fn(), result='captured' if q else _s['trial_done'] or 'no_quote',
                  quote={k: v for k, v in (q or {}).items() if k != 'resync'})
    _save('trials.json', res)
    try:
        os.remove(_path('trial.json'))
    except OSError:
        pass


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
