# -*- coding: utf-8 -*-
"""群益報價旁路（放在看盤程式資料夾，由 watch_tx.py 載入）。

只做一件事：把群益第 1 頁收到的報價抄一份到 arena_feed\\，給獨立程式 arena_bridge.py 讀。
不下單、不連網、不改任何看盤狀態。每個對外函式都自己接住例外，出錯不會影響看盤。
"""
import json, os, threading, time
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
FEED = os.path.join(HERE, 'arena_feed')
MICRO_CANDIDATES = ['TMF00', 'TM00']   # 群益微台近月代碼尚未確認：名稱含「微」才算數
TW = timezone(timedelta(hours=8))
TRY_SEC, MAX_CODES = 90, 20
KEEP_SEC = 36 * 3600

_lock = threading.Lock()
_q = {}                                # 代號 -> 報價
_bars = {}                             # 代號 -> {分鐘: [t,o,h,l,c,v]}
_alive = {}                            # 分鐘 -> 這分鐘收到幾次報價（分辨「沒成交」和「斷線」）
_s = {'micro': None, 'i': 0, 'since': 0.0, 'banned': set(), 'day': '', 'offered': [], 'started': False, 'err': ''}
now_fn = time.time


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


def is_micro_name(name):
    return '微' in (name or '')


def _start():
    if not _s['started']:
        _s['started'] = True
        _s['micro'] = (_load('micro.json', {}) or {}).get('code')
        threading.Thread(target=_writer, daemon=True, name='arena_tap').start()


def _quiet(now):
    """只在非日盤時段試微台代碼：代碼錯會讓整頁訂閱被退回約 10 秒，不能在盤中試。"""
    d = datetime.fromtimestamp(now, TW)
    return d.weekday() >= 5 or not ('08:25' <= d.strftime('%H:%M') < '13:50')


def wanted():
    """要加訂的代碼，接在看盤程式自己的名單後面。"""
    try:
        _start()
        now = now_fn(); day = datetime.fromtimestamp(now, TW).strftime('%Y%m%d')
        if _s['day'] != day:
            _s.update(day=day, banned=set())
        out = []
        if not _quiet(now):
            _s['since'] = 0.0                                    # 進入盤中就先停試，不算失敗
        if _s['micro']:
            out.append(_s['micro'])
        elif _s['i'] < len(MICRO_CANDIDATES) and _quiet(now):
            if _s['since'] and now - _s['since'] > TRY_SEC:      # 訂得到但名稱不是微台，或沒報價
                _s['i'] += 1; _s['since'] = 0.0
            if _s['i'] < len(MICRO_CANDIDATES):
                _s['since'] = _s['since'] or now
                out.append(MICRO_CANDIDATES[_s['i']])
            else:
                _s['err'] = '微台代碼都試過了，沒有一個名稱是微台'
        codes = (_load('want.json', {}) or {}).get('codes') or []
        if _s['since'] and not _s['micro']:
            codes = []                                           # 試代碼時只送那一個，失敗才不會連累個股期
        out += [c for c in codes if isinstance(c, str) and c.isalnum() and c not in out][:MAX_CODES]
        out = [c for c in out if c not in _s['banned']]
        _s['offered'] = out
        return list(out)
    except Exception as e:
        _s['err'] = str(e)[:80]
        return []


def rejected():
    """整頁訂閱失敗：先撤掉旁路加的代碼，讓看盤程式原本的名單在下一輪恢復。"""
    try:
        off = _s['offered']
        if not off:
            return
        if not _s['micro'] and _s['since']:
            _s['i'] += 1; _s['since'] = 0.0
            return
        extra = [c for c in off if c != _s['micro']]
        _s['banned'] |= set(extra or off)
        _s['err'] = '訂閱被退回，今天停用：' + ','.join(extra or off)
    except Exception:
        pass


def _f(s, k, d):
    v = getattr(s, k, None)
    return v / d if v and v > 0 else None


def on_quote(s, d):
    """OnNotifyQuoteLONG 每次呼叫；只更新記憶體。"""
    try:
        if getattr(s, 'nSimulate', 0) or s.nClose <= 0:          # 試撮不算
            return
        now = now_fn(); code = s.bstrStockNo; name = s.bstrStockName or ''
        last, hi, lo, vol = s.nClose / d, _f(s, 'nHigh', d), _f(s, 'nLow', d), s.nTQty or 0
        minute = int(now // 60) * 60
        with _lock:
            _alive[minute] = _alive.get(minute, 0) + 1
            p = _q.get(code)
            dv = 0 if p is None else (vol - p['volume'] if vol >= p['volume'] else vol)
            traded = p['trade_at'] if p else None
            if dv > 0:                                            # 有新成交才組 K 棒
                traded = now
                same = p is not None and vol >= p['volume']
                h = max(last, hi) if same and hi and p['high'] and hi > p['high'] else last
                l = min(last, lo) if same and lo and p['low'] and lo < p['low'] else last
                b = _bars.setdefault(code, {}).get(minute)
                if b is None:
                    _bars[code][minute] = [minute, last, h, l, last, dv]
                else:
                    b[2] = max(b[2], h); b[3] = min(b[3], l); b[4] = last; b[5] += dv
            _q[code] = dict(code=code, name=name, last=last, ref=_f(s, 'nRef', d), open=_f(s, 'nOpen', d), high=hi,
                            low=lo, bid=_f(s, 'nBid', d), ask=_f(s, 'nAsk', d), volume=vol, trade_at=traded, received_at=now)
        if not _s['micro'] and _s['since'] and code == MICRO_CANDIDATES[_s['i']] and is_micro_name(name):
            _s['micro'] = code
    except Exception as e:
        _s['err'] = str(e)[:80]


def dump(full=False):
    now = now_fn()
    with _lock:
        for store in list(_bars.values()) + [_alive]:
            for t in [t for t in store if t < now - KEEP_SEC]:
                del store[t]
        n = None if full else -60
        return {'written_at': now, 'micro': _s['micro'], 'err': _s['err'], 'alive': sorted(_alive)[n:],
                'quotes': {c: dict(q, bars=[list(_bars.get(c, {})[t]) for t in sorted(_bars.get(c, {}))[n:]])
                           for c, q in _q.items()}}


def _writer():
    saved, last_full = None, 0.0
    while True:
        time.sleep(1)
        try:
            _save('quotes.json', dump())
            if now_fn() - last_full > 60:
                last_full = now_fn(); _save('full.json', dump(True))
            if _s['micro'] and _s['micro'] != saved:
                saved = _s['micro']; _save('micro.json', {'code': saved})
        except Exception as e:
            _s['err'] = str(e)[:80]
