# -*- coding: utf-8 -*-
"""盤後結算草稿：同樣的作業和 K 線，每次算出同樣的結果。

只認得寫法明確的條件；看不懂的整筆標「人工判定」，不猜、不計入損益。
結果只存本機 arena_data\\模式\\日期\\settle.json、settle.md，不會寫進 GitHub，也不改任何歷史成績。
主辦人執行 confirm-settle 後，餘額和資格才會寫進 ledger.json，延續到下一個交易日。
"""
import base64, json, math, os, re, urllib.parse
from datetime import date, datetime, timedelta

import arena_bridge as ab

SF_SIZE = {'一般': 2000}


class Manual(Exception):
    pass


# ---------------- 條件解析 ----------------
def norm(s):
    s = (s or '').translate(str.maketrans('（）：；，＞＜＝', '():;,><=')).replace('≥', '>=').replace('≤', '<=')
    s = re.sub(r'(?<=\d),(?=\d{3})', '', s)
    s = re.sub(r'\s+', '', s)
    for m in re.findall(r'\(([^()]*)\)', s):
        if m != '僅無持倉時' and re.search(r'\d|僅|除非|只', m):
            raise Manual(f'括號內有條件：{m}')
    return re.sub(r'\([^()]*\)', '', s)


N = r'(\d+(?:\.\d+)?)(?:元|點)?'
T = r'(\d{1,2}:\d{2})'


def eat(s, rules, filler):
    """依序吃掉認得的句型；剩下的字不是連接詞就放棄。"""
    for pat, fn in rules:
        def rep(m):
            fn(*m.groups()); return '|'
        s = re.sub(pat, rep, s)
    left = re.sub(r'[|,;。、]|' + filler, '', s)
    if left:
        raise Manual(f'看不懂：「{left[:40]}」')


def hm(s):
    h, m = s.split(':')
    return int(h) * 60 + int(m)


def parse_order(sec, it):
    o = dict(sec=sec, after=0, before=24 * 60, conds=[], cancels=[], open_lo=None, open_hi=None, max_stops=None,
             stop=None, stop_or=None, stop_cap=None, close_stop=None, t1=None, t2=None, exit_at=None)
    micro = sec == '台指期規則'
    o['side'] = ab.side_of(it.get('動作') if micro else it.get('方向'))
    if not o['side'] or (micro and norm(it['動作']) not in ('做多', '做空')):
        raise Manual('方向或動作看不懂（平倉、反手要人工判定）')
    code = re.match(r'\d{4,6}', it.get('代號', ''))
    if not micro and not code:
        raise Manual('沒有股票代號')
    o['code'] = 'TMF' if micro else code[0]
    if sec == '個股期':
        spec = it.get('規格') or ''
        if '小型' in spec:
            raise Manual('小型股期（100 股）還沒有自己的報價來源，不用一般股期（2,000 股）代替')
        if spec and not spec.startswith('一般'):
            raise Manual(f'規格看不懂：{spec[:10]}')
        o['size'] = SF_SIZE['一般']
    else:
        o['size'] = 10 if micro else 1000

    def cmp_(dst):
        def f(op, v, w):
            up = (op or '').startswith('>') or w in ('以上', '之上')
            dn = (op or '').startswith('<') or w in ('以下', '之下')
            if up == dn:
                raise Manual('5 分 K 條件沒寫以上或以下')
            strict = op in ('>', '<') or w in ('之上', '之下')
            dst.append((1 if up else -1, float(v), strict))
        return f

    def before(t): o['before'] = min(o['before'], hm(t))
    K5 = r'5分K(?:收盤價?|收在|收)(?:在)?(>=|<=|>|<)?' + N + r'(以上|以下|之上|之下)?'
    OR15 = r'(?:5分K收)?在開盤15分鐘(高|低)點之(上|下)'
    eat(norm(it['條件'] if micro else it['進場條件']), [
        (T + r'後', lambda t: o.update(after=max(o['after'], hm(t)))),
        (T + r'前', before),
        (OR15, lambda a, b: o['conds'].append(('or15', a, 1 if b == '上' else -1))),
        (K5, cmp_(o['conds'])),
        (r'收盤價在()' + N + r'(以上|以下)', cmp_(o['conds'])),
    ], r'且|時|微台|做多|做空|買進?|空|1口|1張')
    if not o['conds']:
        raise Manual('沒有可以用 K 線判定的進場價格')
    eat(norm(it['失效條件']), [
        (T + r'前(?:沒|未)觸發(?:就取消)?', before),
        (T + r'後不新進場', before),
        (r'開盤價低於' + N, lambda v: o.update(open_lo=float(v))),
        (r'開盤價高於' + N, lambda v: o.update(open_hi=float(v))),
        (r'或高於' + N, lambda v: o.update(open_hi=float(v))),
        (r'當天已連續停損(\d)次就停止(?:所有規則)?', lambda n: o.update(max_stops=int(n))),
        (K5 + r'(?:就取消)?', cmp_(o['cancels'])),
    ], r'或|就不做|就取消')

    st = norm(it['停損'])
    m = re.fullmatch(N, st)
    m2 = re.fullmatch(r'開盤15分鐘(高|低)點(?:,最多(\d+)點)?', st)
    m3 = re.fullmatch(r'5分K收盤(>=|<=|>|<)' + N + r'平倉', st)
    if m:
        o['stop'] = float(m[1])
    elif m2:
        if (m2[1] == '低') != (o['side'] > 0):
            raise Manual('開盤區間停損方向不對')
        o['stop_or'] = m2[1]; o['stop_cap'] = float(m2[2]) if m2[2] else None
    elif m3:
        o['close_stop'] = (1 if m3[1][0] == '>' else -1, float(m3[2]), m3[1] in ('>', '<'))
    else:
        raise Manual(f'停損看不懂：「{st[:30]}」')
    if micro:
        ex = re.sub(r';全天最多來回10次、13:30前全部平倉$', '', norm(it['出場']))
        m = re.fullmatch(r'(?:觸及)?' + N + r'(?:平倉)?(?:,?或' + T + r'(?:時間出場|前平倉))?', ex)
        if not m:
            raise Manual(f'出場看不懂：「{ex[:30]}」')
        o['t1'] = o['t2'] = float(m[1]); o['exit_at'] = hm(m[2]) if m[2] else None
    else:
        for k in ('T1', 'T2'):
            m = re.fullmatch(N, norm(it[k]))
            if not m:
                raise Manual(f'{k} 不是明確價格')
            o[k.lower()] = float(m[1])
    return o


# ---------------- 成本 ----------------
def tick_size(p):
    for lim, t in ((10, .01), (50, .05), (100, .1), (500, .5), (1000, 1)):
        if p < lim:
            return t
    return 5


def cost(sec, size, a, b, side):
    """a 進場價、b 出場價（原價）。回傳 (費稅, 滑價)，單位元。"""
    if sec == '現股當沖':
        sell = b if side > 0 else a
        fee = sum(max(20, int(p * size * .001425)) for p in (a, b)) + int(sell * size * .0015)
        slip = (tick_size(a) + tick_size(b)) * size
    else:
        fee = (40 if sec == '台指期規則' else 50) + sum(round(p * size * .00002) for p in (a, b))
        slip = 2 * size if sec == '台指期規則' else (tick_size(a) + tick_size(b)) * size
    return fee, round(slip)


# ---------------- 模擬 ----------------
def minute_of(ts):
    d = datetime.fromtimestamp(ts, ab.TW)
    return d.hour * 60 + d.minute


def hit(c, sg, v, strict):
    return (c > v if strict else c >= v) if sg > 0 else (c < v if strict else c <= v)


def simulate(orders, bars, opt, balances, closes=None):
    """orders：parse_order 的結果，另含 ver、start、end（分鐘，可帶小數＝精確到秒）。bars：{(sec, code): [[t,o,h,l,c,v]]}。
    closes：{(sec, code): 確認過的收盤價}。review 不是空的＝有無法可靠判斷的地方，這份結果不能當成績。"""
    data, trades, notes, review = {}, [], [], []
    for k, rows in bars.items():
        rows = sorted(r for r in rows if 525 <= minute_of(r[0]) <= 825)
        if not rows:
            continue
        m1 = {minute_of(r[0]): r for r in rows}
        ses = ab.session_of('stock' if k[0] == '現股當沖' else 'micro_future', rows[0][0])
        # 只收整盤都確認完整的 K 線（completeness 把關），所以沒有 K 棒的分鐘就是沒成交
        m5 = {minute_of(r[0]) + 5: r for r in ab.bars5(rows, ses[1] + 1, {t: 'trade' for t in range(int(ses[0]), int(ses[1]), 60)})}
        s0 = 540 if k[0] == '現股當沖' else 525
        first = [m1[m] for m in range(s0, s0 + 15) if m in m1]
        data[k] = dict(m1=m1, m5=m5, open=rows[0][1],
                       close=(closes or {}).get(k, rows[-1][4] if closes is None and minute_of(rows[-1][0]) >= (809 if s0 == 540 else 819) else None),
                       hi=max(r[2] for r in first) if first else None, lo=min(r[3] for r in first) if first else None)
    acc = {a: dict(start=balances[a], cash=balances[a], halt=False, peak_bad='') for a in ('stock', 'future')}
    pos, fired, stops, rounds = [], set(), 0, 0
    A = lambda o: 'stock' if o['sec'] == '現股當沖' else 'future'

    def mark(p, m):
        """還沒平倉的部位目前值多少：進場後最近一筆成交價；進場後還沒人成交，就是進場那一筆。只用來看風控，不當平倉價。"""
        d = data[p['o']['sec'], p['o']['code']]['m1']
        return next((d[x][4] for x in range(m, p['m'] - 1, -1) if x in d), p['entry'])

    def drop(p, m, why):
        """平倉價不明：不拿別的價格代替，這筆不算，整份標成要人工判定。"""
        pos.remove(p); review.append(f'{p["o"]["code"]} {m // 60:02}:{m % 60:02} {why}，平倉價要人工判定')

    def close(p, px, m, why):
        nonlocal stops, rounds
        o = p['o']; pos.remove(p)
        gross = (px - p['entry']) * o['side'] * o['size']
        fee, slip = cost(o['sec'], o['size'], p['entry'], px, o['side'])
        net = round(gross - fee - slip)
        acc[A(o)]['cash'] += net
        trades.append(dict(section=o['sec'], code=o['code'], side='多' if o['side'] > 0 else '空', version=o['ver'],
                           entry_time=f'{p["m"] // 60:02}:{p["m"] % 60:02}', entry=p['entry'], exit_time=f'{m // 60:02}:{m % 60:02}',
                           exit=px, reason=why, gross=round(gross), fees=fee, slippage=slip, net=net))
        if o['code'] == 'TMF':
            rounds += 1; stops = stops + 1 if why == '停損' else 0

    def margin(o, px):
        """一口要多少原始保證金。要是有限、大於零的數字（個股期是 0 到 1 的比例），否則回 None＝未知。"""
        mg = opt['margin'] if isinstance(opt.get('margin'), dict) else {}
        if o['code'] == 'TMF':
            r = mg.get('TMF')
        else:
            rs = mg.get('stock_future_rates')
            r = (rs if isinstance(rs, dict) else {}).get(o['code'], mg.get('stock_future_rate'))
        if isinstance(r, bool) or not isinstance(r, (int, float)) or not math.isfinite(r) or r <= 0:
            return None
        return r if o['code'] == 'TMF' else px * o['size'] * r if r <= 1 else None

    def leave(p, d, m):
        """這一分鐘會不會停損或停利：回傳 (價格, 原因) 或 None。同一分鐘都碰到，先算停損。"""
        o, b, e = p['o'], d['m1'].get(m), m + 1
        if not b or not (o['code'] == 'TMF' or m < 805):
            return None
        sd = o['side']
        if p['stop'] is not None and (b[3] <= p['stop'] if sd > 0 else b[2] >= p['stop']):
            return (min(b[1], p['stop']) if sd > 0 else max(b[1], p['stop'])), '停損'
        if b[2] >= p['target'] if sd > 0 else b[3] <= p['target']:
            return (max(b[1], p['target']) if sd > 0 else min(b[1], p['target'])), '停利'
        if o['close_stop'] and e % 5 == 0 and e in d['m5'] and hit(d['m5'][e][4], *o['close_stop']):
            return d['m5'][e][4], '停損'
        return None

    def risk(a, eq, e, sure):
        """權益碰到門檻就停止開新倉。sure=False：最壞情況碰得到，但一分鐘 K 線看不出是不是真的同時發生。"""
        c = acc[a]; s = c['start']
        lim = s * .9 if a == 'stock' else 100000 if s >= 100000 else 60000 if s >= 60000 else 30000
        broke, out = (eq <= lim if a == 'stock' else eq < lim), a == 'future' and eq < 30000
        if (broke and not c['halt']) or (out and not c.get('out')):
            t = f'{e // 60:02}:{e % 60:02} {"現股" if a == "stock" else "期貨"}帳戶'
            c['halt'] = True; c['out'] = c.get('out') or out
            (notes if sure else review).append(t + ('觸發風控，停止開新倉' if sure else '可能碰到風控門檻，1 分 K 無法確認，要人工判定') + ('（出局）' if out else ''))

    for m in range(525, 825):                                  # m：這根 1 分 K 的開始分鐘
        e = m + 1
        # 先看這一分鐘最差的價格有沒有碰到風控，再處理出場
        for a, c in acc.items():
            ps = [p for p in pos if A(p['o']) == a]
            if not ps:
                continue
            worst, sure = c['cash'], len(ps) == 1
            for p in ps:
                d, sd = data[p['o']['sec'], p['o']['code']], p['o']['side']
                b, x = d['m1'].get(m), leave(p, d, m)
                px = mark(p, m) if not b else x[0] if x and x[1] == '停損' and p['stop'] is not None else b[3] if sd > 0 else b[2]
                if x and x[1] == '停利':
                    sure = False                                  # 先碰到停利還是先碰到低點，看不出來
                worst += (px - p['entry']) * sd * p['o']['size']
            risk(a, worst, e, sure)
        for p in list(pos):
            o = p['o']; d = data[o['sec'], o['code']]; x = leave(p, d, m)
            if x:
                close(p, x[0], e, x[1])
            elif o['code'] == 'TMF' and e >= min(810, o['exit_at'] or 810):
                if m in d['m1']:
                    close(p, d['m1'][m][4], e, '時間出場')
                else:
                    drop(p, e, '時間出場那一分鐘沒有成交')
        for a, c in acc.items():
            risk(a, c['cash'] + sum((mark(p, m) - p['entry']) * p['o']['side'] * p['o']['size'] for p in pos if A(p['o']) == a), e, True)
        if e % 5:
            continue
        for o in orders:
            k = (o['sec'], o['code'], o['side']); micro = o['code'] == 'TMF'; d = data.get(k[:2])
            if o.get('dead') or not d or e not in d['m5'] or e > o['end']:
                continue
            if max(x for x in range(e - 5, e) if x in d['m1']) < o['start']:
                continue                                          # 決定收盤價的那一分鐘在交卷以前就開始了：不能用來觸發
            if any(hit(d['m5'][e][4], *c) for c in o['cancels']):
                o['dead'] = '失效'; continue
            if e - 5 < o['after'] or e > o['before'] or acc[A(o)]['halt'] or e >= (810 if micro else 805):
                continue
            if micro and (any(p['o']['code'] == 'TMF' for p in pos) or rounds >= 10 or (o['max_stops'] and stops >= o['max_stops'])):
                continue
            if not micro and k in fired:
                continue
            if (o['open_lo'] and d['open'] < o['open_lo']) or (o['open_hi'] and d['open'] > o['open_hi']):
                o['dead'] = '開盤價不符'; continue
            px, ok = d['m5'][e][4], True
            for c in o['conds']:
                if c[0] == 'or15':
                    v = d['hi'] if c[1] == '高' else d['lo']
                    ok &= v is not None and hit(px, c[2], v, True)
                else:
                    ok &= hit(px, *c)
            if not ok:
                continue
            if o['ver'] == 1 and o['end'] < 1440 and abs(e - o['end']) < 1e-9:
                # 第一版訊號和第二版提交在同一秒：commit 只到秒，分不出先後。主辦人訂規則以前不猜
                o['dead'] = '和第二版同秒'; review.append(f'{o["code"]} {e // 60:02}:{e % 60:02}:00 第一版的訊號和第二版提交在同一秒，算哪一版要人工判定')
                continue
            if opt['fill'] == 'next_open':
                nb = d['m1'].get(e)
                if not nb:
                    o['dead'] = '進場價不明'; review.append(f'{o["code"]} {e // 60:02}:{e % 60:02} 觸發後下一分鐘沒有成交，進場價要人工判定')
                    continue
                px = nb[1]
            sd, stop = o['side'], o['stop']
            if o['stop_or']:
                stop = d['lo'] if o['stop_or'] == '低' else d['hi']
                if o['stop_cap']:
                    stop = max(stop, px - o['stop_cap']) if sd > 0 else min(stop, px + o['stop_cap'])
            target = o['t2'] if opt['target'] == 'T2' else o['t1']
            if (target - px) * sd <= 0 or (stop is not None and (px - stop) * sd <= 0):
                if not o.get('odd'):
                    o['odd'] = True; review.append(f'{o["code"]} {e // 60:02}:{e % 60:02} 觸發時已越過停損或目標，沒有進場，請人工確認')
                continue
            if A(o) == 'stock':
                if px * 1000 + sum(p['entry'] * 1000 for p in pos if A(p['o']) == 'stock') > 100000:
                    o['dead'] = '超過現股 10 萬上限'; notes.append(f'{o["code"]} 觸發但超過現股 10 萬上限，不成交'); continue
            else:
                need = [margin(o, px)] + [margin(p['o'], p['entry']) for p in pos if A(p['o']) == 'future']
                if None in need:
                    o['dead'] = '保證金未知'; review.append(f'{o["code"]} {e // 60:02}:{e % 60:02} 觸發，但當日原始保證金未知，不模擬成交')
                    continue
                if sum(need) > 140000:
                    notes.append(f'{o["code"]} 觸發但超過期貨保證金上限，不成交')
                    if not micro: o['dead'] = '超過保證金上限'
                    continue
            fired.add(k)
            pos.append(dict(o=o, entry=px, m=e, stop=stop, target=target))
    for p in list(pos):
        d = data[p['o']['sec'], p['o']['code']]
        if d['close'] is None:
            drop(p, 805, '沒有確認過的收盤價')
        else:
            close(p, d['close'], max(d['m1']) + 1, '收盤價結算')
    for a in acc:
        risk(a, acc[a]['cash'], 825, True)
    for o in orders:
        if (o['sec'], o['code']) not in data:
            notes.append(f'{o["sec"]} {o["code"]} 沒有 K 線，無法結算')
    return dict(trades=trades, notes=list(dict.fromkeys(notes)), review=list(dict.fromkeys(review)),
                accounts={a: dict(start=c['start'], net=c['cash'] - c['start'], end=c['cash'], halted=c['halt'], out=bool(c.get('out')))
                          for a, c in acc.items()})


# ---------------- 取作業、取 K 線 ----------------
def history(repo, branch, path, day, fetch=ab.http_json, token=''):
    """從 git 紀錄取當天的每一版（只讀）：[(提交時間, 內容)]。準不準時由 pick_versions 判斷。"""
    h = {'Authorization': 'Bearer ' + token} if token else {}
    base, q, out = f'https://api.github.com/repos/{repo}/', urllib.parse.quote, []
    for c in reversed(fetch(f'{base}commits?path={q(path, safe="")}&sha={q(branch, safe="")}&per_page=50', h)):
        t = datetime.fromisoformat(c['commit']['committer']['date'].replace('Z', '+00:00')).astimezone(ab.TW)
        if t.date() == day:
            out.append((t, base64.b64decode(fetch(f'{base}contents/{q(path)}?ref={c["sha"]}', h)['content']).decode('utf-8')))
    return out


def pick_versions(hist):
    """第一版：08:30:00 以前的最後一次。第二版：09:30:00 以前、標明第二版的最後一次。
    自動交卷兩版是兩個檔案；手動交的仍可能照舊寫在同一個檔案，所以看標頭和時間，不看檔名。
    版本看不懂的不採用，late() 會標出來。第一版沒有準時的，先拿第一次遲交的來算草稿，late() 會標成要主辦人決定。"""
    hist = sorted(hist, key=lambda x: x[0])
    ver = lambda x: ab.version_of(x[1])
    two = [x for x in hist if ver(x) == 2 and x[0].strftime('%H:%M:%S') <= ab.V2_END + ':00']
    one = [x for x in hist if ver(x) == 1 and x[0].strftime('%H:%M:%S') <= ab.V2_END + ':00' and (not two or x[0] < two[-1][0])]
    early = [x for x in one if x[0].strftime('%H:%M:%S') <= ab.V1_END + ':00']
    return (early[-1] if early else one[0] if one else None), (two[-1] if two else None)


def late(hist, v1, v2):
    """時間不合規定、不能自己決定算不算的情況。"""
    out, f = [], lambda x: x[0].strftime('%H:%M:%S')
    if v1 and f(v1) > ab.V1_END + ':00':
        out.append(f'第一版 {f(v1)} 才交，超過 08:30:00，算不算由主辦人決定')
    if v2 and f(v2) < '09:15:00':
        out.append(f'第二版 {f(v2)} 就交了，早於 09:15:00，算不算由主辦人決定')
    x = [x for x in hist if ab.version_of(x[1]) is None]
    if x:
        out.append(f'有 {len(x)} 次提交的版本看不懂（最早 {f(min(x))}），沒有採用，由主辦人決定')
    x = [x for x in hist if ab.version_of(x[1]) == 1 and x != v1 and ab.V1_END + ':00' < f(x) <= ab.V2_END + ':00']
    if x:
        out.append(f'08:30:00 以後又有 {len(x)} 次標成第一版的提交（最早 {f(min(x))}），沒有採用，由主辦人決定')
    x = [x for x in hist if f(x) > ab.V2_END + ':00']
    if x:
        out.append(f'09:30:00 以後又有 {len(x)} 次提交（最早 {f(min(x))}），沒有採用，由主辦人決定')
    return out


def orders_from(v1, v2, ai=None, sf=None):
    """先驗證整份作業（格式、日期、選手、版本）。不合格的整份標人工判定，不會變成「沒有單」。
    日期以提交那一天為準；ai 沒給時，只檢查標頭寫的是不是四位選手之一。"""
    out, manual = [], []
    sec_ = lambda x: x.hour * 60 + x.minute + x.second / 60        # 精確到秒
    cut = sec_(v2[0]) if v2 else 24 * 60
    for ver, v in ((1, v1), (2, v2)):
        if not v:
            continue
        start = sec_(v[0])
        who = ai or ab.ai_of(v[1])
        bad = ab.validate_plan(v[1], who, ver, v[0].date(), sf) if who else ['AI 名稱不是參賽者']
        if bad:
            manual.append(dict(version=ver, section='整份作業', no=0, code='-', reason='作業不合格：' + '；'.join(bad)))
            continue
        items = ab.parse_plan(v[1])
        for sec in ab.SECTIONS:
            for i, it in enumerate(items[sec], 1):
                try:
                    if any(c in ab.BANNED for c in ab.codes_in([it])):
                        raise Manual('禁止交易的股票')
                    o = parse_order(sec, it)
                    out.append(dict(o, ver=ver, start=start, end=cut if ver == 1 else 24 * 60))
                except (Manual, KeyError) as e:
                    manual.append(dict(version=ver, section=sec, no=i, code=it.get('代號', '微台'), reason=str(e)))
    return out, manual


def completeness(raw, day, daily=None, want=None):
    """這個商品自己的整盤資料要完整，收盤也要有自己的證據。回傳 (不完整的原因, 收盤價)；完整時原因是 None。
    daily：期交所當天日報（ab.daily_rows 的結果）；個股期一定要有，而且開高低收量都要相同。
    want：(作業段落, 代號)，有給就確認這筆行情真的是這個商品。"""
    if raw['error']:
        return raw['error'], None
    t0 = datetime(day.year, day.month, day.day, tzinfo=ab.TW).timestamp()
    if want:
        got = {'stock': ('現股當沖', raw.get('id')), 'stock_future': ('個股期', raw.get('underlying')),
               'micro_future': ('台指期規則', raw.get('product'))}.get(raw['kind'])
        if got != tuple(want):
            return '行情不是這個商品', None
    # 最後報價要屬於結算當天的日盤：現股 09:00 到當天結束，期貨 08:45 到 15:00（夜盤開始）以前
    a, b = (540, 1440) if raw['kind'] == 'stock' else (525, 900)
    for k in ('source_ts', 'feed_ts'):
        if not raw.get(k) or not t0 + a * 60 <= raw[k] < t0 + b * 60:
            return f'最後報價不是 {day} 日盤的', None
    if raw.get('date') and raw['date'] != str(day):
        return f'報價日期是 {raw["date"]}，不是 {day}', None
    rows = [b for b in raw['m1'] if datetime.fromtimestamp(b[0], ab.TW).date() == day]
    if not rows:
        return '當天沒有 K 線', None
    if ab.bad_bars(rows, t0 + 86400):
        return ab.bad_bars(rows, t0 + 86400), None
    # 現股 13:25 起是收盤集合競價、個股期 13:25 後只用收盤價，這兩段改用收盤證據確認；微台 13:30 前一定平倉
    a, b = {'stock': (540, 805), 'micro_future': (525, 810)}.get(raw['kind'], (525, 805))
    s = list(ab.minute_states(rows, raw.get('cover'), t0 + a * 60, t0 + b * 60).values())
    out, miss = s.count('outage'), s.count('missing')
    if out or miss:
        return f'行情中斷 {out} 分鐘、缺資料 {miss} 分鐘', None
    if raw['kind'] == 'stock':
        if not raw.get('closed') and (raw.get('source_ts') or 0) < t0 + 810 * 60:
            return '沒有收到這檔股票 13:30 的收盤', None
        # 收盤價要有兩個證據：報價，加上 13:30 收盤集合競價真的有成交的那根 K 線
        # 只認剛好 13:30 那一根。之後還有 K 線（盤後定價、延後收盤）就不猜，交給人工
        at = datetime.fromisoformat(f'{day}T{CLOSE_BAR}:00+08:00').timestamp()
        if any(x[0] > at for x in rows):
            return '13:30 以後還有 K 線，不能確認哪一根是正式收盤', None
        tail = [x for x in rows if x[0] == at and x[5] > 0]
        if not tail:
            return '沒有 13:30 收盤成交的 K 線，收盤價不能確認', None
        if not ab.num(raw['last']) or tail[-1][4] != raw['last']:
            return '收盤報價和最後一根 K 線不同', None
        return None, raw['last']
    if raw['kind'] == 'stock_future':
        o = ((daily or {}).get((raw.get('product'), raw.get('contract_month'))) or {}).get('一般')
        if not o:
            return WAIT_DAILY, None
        if o.get('date') != day.strftime('%Y%m%d'):
            return '期交所日報的日期和結算日不同', None
        diff = [k for k in ab.OHLC + ('volume',) if o.get(k) is None or raw.get(k) != o[k]]
        return (f'和期交所日報不同（{"、".join(diff)}），收盤不能確認', None) if diff else (None, o['last'])
    return None, None


CLOSE_BAR = '13:30'                  # 收盤集合競價那根 K 線的開始時間；設定檔的 close_bar 相同才算經過實機確認
WAIT_DAILY = '期交所當天日報還沒有這個合約，收盤不能確認'


def carry(cfg, cal, day):
    """各家今天的起始餘額和資格：上一個交易日確認過的結算；第一天用主辦人填的 opening。回傳 (資料, 原因)。"""
    led = ab.load_json(os.path.join(cfg['data_dir'], 'ledger.json'), {})
    op = cfg['settle'].get('opening') or {}
    if op.get('day') == str(day):
        src, name = op.get('ais') or {}, '設定檔 opening'
    else:
        d = day - timedelta(days=1)
        while cal.is_trading_day(d) is False and (day - d).days < 20:
            d -= timedelta(days=1)
        if cal.is_trading_day(d) is not True:
            return {}, '休市日查不到，無法確認上一個交易日'
        src, name = led.get(str(d)) or {}, f'{d} 的確認結算'
    miss = [a for a in cfg['ais'] if not all(isinstance((src.get(a) or {}).get(k), (int, float)) for k in ('stock', 'future'))]
    return {a: src[a] for a in cfg['ais'] if a not in miss}, f'{name}缺少餘額：{"、".join(miss)}' if miss else None


def confirm(cfg, day):
    """主辦人確認後才寫進 ledger。已經確認過的日子不能再改。"""
    p = os.path.join(cfg['data_dir'], 'ledger.json')
    o, led = ab.load_json(os.path.join(cfg['data_dir'], str(day), 'settle.json'), None), ab.load_json(p, {})
    if not o or o.get('ready') is not True:
        raise ab.ArenaError('這一天沒有完整的結算草稿，不能確認')
    if str(day) in led:
        raise ab.ArenaError('這一天已經確認過，不能更改')
    led[str(day)] = {a: dict(stock=r['accounts']['stock']['end'], future=r['accounts']['future']['end'], out=r['out']) for a, r in o['result'].items()}
    ab.save_json(p, led)
    return f'{day} 已確認，餘額會延續到下一個交易日'


def fetch_bars(runner, day, need, folder):
    """回傳 (完整的 {商品: {m1, close}}, 不完整的 {商品: 原因})。確認完整的存下來就固定，重算結果才會一樣。"""
    path, held_path = os.path.join(folder, 'bars.json'), os.path.join(folder, 'futures_raw.json')
    saved, now, mk, cfg = ab.load_json(path, {}), runner.clock(), runner.market, runner.cfg
    todo, lack = [k for k in need if '|'.join(k) not in saved], {}
    if not todo:
        return saved, {}
    if day != now.date():
        return saved, {k: '當天沒有存下完整資料，不能事後補算' for k in todo}
    raws = {('現股當沖', r['id']): r for r in mk.stocks([c for s, c in todo if s == '現股當沖'])}
    fut = [k for k in todo if k[0] != '現股當沖']
    held = ab.load_json(held_path, {})                         # 期貨 15:00 起是夜盤，要在那之前把日盤留下來
    if fut and now.strftime('%H:%M') < '14:55':
        got = mk.futures([c for s, c in fut if s == '個股期'])
        for k, r in zip([('台指期規則', 'TMF')] + [k for k in fut if k[0] == '個股期'], got):
            if k in fut and not r['error']:
                held['|'.join(k)] = r
            elif k in fut and '|'.join(k) not in held:
                raws[k] = r
        ab.save_json(held_path, held)
    raws.update({k: held['|'.join(k)] for k in fut if '|'.join(k) in held})
    daily = None
    if any(s == '個股期' for s, _ in fut):
        try:
            daily = mk.daily(day)
        except Exception as e:
            runner.log('warn', 'taifex_daily_failed', error=ab.redact(e)[:160])
    for k in todo:
        why, px = ('富果收盤 K 線的時間還沒實機確認（close_bar）', None) if k[0] == '現股當沖' and cfg['settle'].get('close_bar') != CLOSE_BAR else \
            completeness(raws[k], day, daily, k) if k in raws else ('15:00 以前沒有留下日盤資料', None)
        if why:
            lack[k] = why
        else:
            saved['|'.join(k)] = dict(m1=[b for b in raws[k]['m1'] if datetime.fromtimestamp(b[0], ab.TW).date() == day], close=px)
    ab.save_json(path, saved)
    return saved, lack


def run_day(runner, day):
    cfg, opt = runner.cfg, runner.cfg['settle']
    now = runner.clock()
    if day > now.date() or (day == now.date() and now.strftime('%H:%M') < ab.SETTLE_AT):
        raise ab.ArenaError('還沒收盤，不能讀四家作業')
    if str(day) in ab.load_json(os.path.join(cfg['data_dir'], 'ledger.json'), {}):
        raise ab.ArenaError('這一天已經確認過，不重算')
    g, tok = cfg['github'], os.environ.get('ARENA_GITHUB_TOKEN', '')
    allp, sf = {}, ab.stock_futures_list(cfg['sf_list'])
    for ai in cfg['ais']:
        paths = [f'{day}/{ai}.md', f'{day}/{ai}_v2.md'] if g.get('mode') == 'live' else [f'test/arena-bridge/{day}/{ai}_v{v}.md' for v in (1, 2)]
        hist = [x for p in paths for x in history(g['repo'], g['branch'], p, day, token=tok)]
        v1, v2 = pick_versions(hist)
        allp[ai] = dict(v1=v1, v2=v2, late=late(hist, v1, v2), orders=orders_from(v1, v2, ai, sf), only=orders_from(v1, None, ai, sf))
    folder = os.path.join(cfg['data_dir'], str(day))
    need = sorted({(o['sec'], o['code']) for v in allp.values() for o in v['orders'][0] + v['only'][0]})
    saved, lack = fetch_bars(runner, day, need, folder)
    bars = {k: saved['|'.join(k)]['m1'] for k in need if '|'.join(k) in saved}
    closes = {k: saved['|'.join(k)]['close'] for k in bars}
    start, no_start = carry(cfg, runner.cal, day)
    common = [no_start] if no_start else []
    if opt.get('rules_confirmed') is not True:
        common.append('進場價和停利規則還沒經主辦人確認（rules_confirmed）')
    margin = opt['margin'] if opt['margin'].get('day') == str(day) else {}      # 不是當天的保證金一律當成未知
    res = {}
    for ai, v in allp.items():
        s = start.get(ai) or dict(opt['balances'], out=False)
        out = s.get('out') is True

        def play(pair):
            orders, manual = pair
            use = [] if out else [dict(o) for o in orders if (o['sec'], o['code']) not in lack]
            sim = simulate(use, bars, dict(opt, margin=margin), {k: s[k] for k in ('stock', 'future')}, closes)
            why = [] if out else [f'{a} {c}：{lack[a, c]}' for a, c in sorted({(o['sec'], o['code']) for o in orders} & set(lack))]
            why += [f'{len(manual)} 筆單要人工判定'] if manual and not out else []
            return sim, why + sim['review']
        sim, why = play(v['orders'])
        one, why1 = play(v['only'])
        why = common + v['late'] + why + ([] if v['v1'] or v['v2'] or out else ['沒有作業'])
        gone = out or sim['accounts']['future']['out']
        res[ai] = dict(sim, manual=v['orders'][1], has_v1=bool(v['v1']), has_v2=bool(v['v2']), ready=not why, not_ready=why, out=gone,
                       v1_only=dict(trades=one['trades'], accounts=None if common + why1 or not v['v1'] else one['accounts'],
                                    not_ready=common + why1 + ([] if v['v1'] else ['沒有第一版'])))
        if out:
            res[ai]['notes'] = ['已出局，當天不交易'] + res[ai]['notes']
        if why:                                                 # 不完整就不給帳戶結果，避免被當成正式成績
            res[ai]['accounts'] = None
    ready = all(r['ready'] for r in res.values())
    o = dict(day=str(day), mode=g.get('mode'), ready=ready, status='草稿，等主辦人確認' if ready else '資料不完整，不能結算',
             options={k: opt.get(k) for k in ('fill', 'target', 'rules_confirmed')}, result=res)
    ab.save_json(os.path.join(folder, 'settle.json'), o)
    with open(os.path.join(folder, 'settle.md'), 'w', encoding='utf-8') as f:
        f.write(report(o))
    runner.log('info' if ready else 'warn', 'settled', day=str(day), ready=ready, reasons={a: r['not_ready'] for a, r in res.items() if not r['ready']})
    return dict(ready=ready, waiting=WAIT_DAILY in lack.values(), file='settle.md')


def report(o):
    L = [f'# {o["day"]} 結算（{o["status"]}）', '',
         f'進場價用 {o["options"]["fill"]}、停利用 {o["options"]["target"]}{"" if o["options"]["rules_confirmed"] else "（待主辦人確認）"}。']
    for ai, r in o['result'].items():
        L += ['', f'## {ab.AIS[ai]}']
        if r['ready']:
            L += [f'現股 {r["accounts"]["stock"]["net"]:+,}　期貨 {r["accounts"]["future"]["net"]:+,}', '']
        else:
            L += ['**不能結算，下面的單只供核對，不是成績。**'] + [f'- 原因：{w}' for w in r['not_ready']] + ['']
        if r['trades']:
            L += ['| 商品 | 方向 | 進場 | 出場 | 原因 | 淨損益 |', '|---|---|---|---|---|---|']
            L += [f'| {t["code"]} | {t["side"]} | {t["entry_time"]} {t["entry"]:g} | {t["exit_time"]} {t["exit"]:g} | {t["reason"]} | {t["net"]:+,} |'
                  for t in r['trades']] + ['']
        L += [f'- 人工判定：第{m["version"]}版 {m["section"]} 第 {m["no"]} 筆 {m["code"]}：{m["reason"]}' for m in r['manual']]
        L += [f'- {n}' for n in r['notes']]
        a = r['v1_only']['accounts']
        L += ['', '只照第一版（對照用，不影響排名）：' + (f'現股 {a["stock"]["net"]:+,}　期貨 {a["future"]["net"]:+,}' if a else '不能結算：' + '；'.join(r['v1_only']['not_ready']))]
    return '\n'.join(L) + '\n'
