# -*- coding: utf-8 -*-
"""盤後結算草稿：同樣的作業和 K 線，每次算出同樣的結果。

只認得寫法明確的條件；看不懂的整筆標「人工判定」，不猜、不計入損益。
結果只存本機 arena_data\\日期\\settle.json、settle.md，不會寫進 GitHub，也不改任何歷史成績。
"""
import base64, json, os, re, urllib.parse
from datetime import datetime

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
            raise Manual('小型股期還沒有自己的報價來源，不用一般股期代替')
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


def simulate(orders, bars, opt, balances):
    """orders：parse_order 的結果，另含 ver、start、end（分鐘）。bars：{(sec, code): [[t,o,h,l,c,v]]}。"""
    data, trades, notes = {}, [], []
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
        data[k] = dict(m1=m1, m5=m5, open=rows[0][1], close=rows[-1][4],
                       hi=max(r[2] for r in first) if first else None, lo=min(r[3] for r in first) if first else None)
    acc = {a: dict(start=balances[a], cash=balances[a], halt=False, peak_bad='') for a in ('stock', 'future')}
    pos, fired, stops, rounds = [], set(), 0, 0
    A = lambda o: 'stock' if o['sec'] == '現股當沖' else 'future'

    def price(p, m):
        d = data[p['o']['sec'], p['o']['code']]['m1']
        for x in range(m, m - 30, -1):
            if x in d:
                return d[x][4]
        return p['entry']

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
        r = opt['margin'].get('TMF') if o['code'] == 'TMF' else opt['margin'].get('stock_future_rate')
        return None if r is None else r if o['code'] == 'TMF' else px * o['size'] * r

    for m in range(525, 825):                                  # m：這根 1 分 K 的開始分鐘
        e = m + 1
        for p in list(pos):
            o = p['o']; micro = o['code'] == 'TMF'; d = data[o['sec'], o['code']]
            b = d['m1'].get(m)
            if b and (micro or m < 805):
                sd = o['side']
                stopped = p['stop'] is not None and (b[3] <= p['stop'] if sd > 0 else b[2] >= p['stop'])
                won = b[2] >= p['target'] if sd > 0 else b[3] <= p['target']
                if stopped:                                    # 同一根同時碰到，先算停損
                    close(p, min(b[1], p['stop']) if sd > 0 else max(b[1], p['stop']), e, '停損'); continue
                if won:
                    close(p, max(b[1], p['target']) if sd > 0 else min(b[1], p['target']), e, '停利'); continue
                if o['close_stop'] and e % 5 == 0 and e in d['m5'] and hit(d['m5'][e][4], *o['close_stop']):
                    close(p, d['m5'][e][4], e, '停損'); continue
            if micro and e >= min(810, o['exit_at'] or 810):
                close(p, price(p, m), e, '時間出場')
        for a, c in acc.items():
            eq = c['cash'] + sum((price(p, m) - p['entry']) * p['o']['side'] * p['o']['size'] for p in pos if A(p['o']) == a)
            lim = c['start'] * .9 if a == 'stock' else 100000 if c['start'] >= 100000 else 60000 if c['start'] >= 60000 else 30000
            if a == 'future' and eq < 30000:
                c['out'] = True
            if not c['halt'] and eq <= lim if a == 'stock' else not c['halt'] and eq < lim:
                c['halt'] = True; notes.append(f'{e // 60:02}:{e % 60:02} {"現股" if a == "stock" else "期貨"}帳戶觸發風控，停止開新倉')
        if e % 5:
            continue
        for o in orders:
            k = (o['sec'], o['code'], o['side']); micro = o['code'] == 'TMF'; d = data.get(k[:2])
            if o.get('dead') or not d or e not in d['m5'] or not (o['start'] <= e < o['end']):
                continue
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
            if opt['fill'] == 'next_open':
                nb = d['m1'].get(e)
                if not nb:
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
                    o['odd'] = True; notes.append(f'{o["code"]} {e // 60:02}:{e % 60:02} 觸發時已越過停損或目標，沒有進場，請人工確認')
                continue
            if A(o) == 'stock':
                if px * 1000 + sum(p['entry'] * 1000 for p in pos if A(p['o']) == 'stock') > 100000:
                    o['dead'] = '超過現股 10 萬上限'; notes.append(f'{o["code"]} 觸發但超過現股 10 萬上限，不成交'); continue
            else:
                need = [margin(o, px)] + [margin(p['o'], p['entry']) for p in pos if A(p['o']) == 'future']
                if None in need:
                    notes.append(f'{o["code"]} 沒有設定當日原始保證金，沒檢查 14 萬上限')
                elif sum(need) > 140000:
                    notes.append(f'{o["code"]} 觸發但超過期貨保證金上限，不成交')
                    if not micro: o['dead'] = '超過保證金上限'
                    continue
            fired.add(k)
            pos.append(dict(o=o, entry=px, m=e, stop=stop, target=target))
    for p in list(pos):
        d = data[p['o']['sec'], p['o']['code']]
        close(p, d['close'], max(d['m1']) + 1, '收盤價結算')
    for o in orders:
        if (o['sec'], o['code']) not in data:
            notes.append(f'{o["sec"]} {o["code"]} 沒有 K 線，無法結算')
    return dict(trades=trades, notes=list(dict.fromkeys(notes)),
                accounts={a: dict(start=c['start'], net=c['cash'] - c['start'], end=c['cash'], halted=c['halt'], out=bool(c.get('out')))
                          for a, c in acc.items()})


# ---------------- 取作業、取 K 線 ----------------
def history(repo, branch, path, day, fetch=ab.http_json, token=''):
    """從 git 紀錄取當天 09:30 以前的每一版（只讀）：[(提交時間, 內容)]。"""
    h = {'Authorization': 'Bearer ' + token} if token else {}
    base, q, out = f'https://api.github.com/repos/{repo}/', urllib.parse.quote, []
    for c in reversed(fetch(f'{base}commits?path={q(path, safe="")}&sha={q(branch, safe="")}&per_page=50', h)):
        t = datetime.fromisoformat(c['commit']['committer']['date'].replace('Z', '+00:00')).astimezone(ab.TW)
        if t.date() == day and t.strftime('%H:%M:%S') <= ab.V2_END + ':59':
            out.append((t, base64.b64decode(fetch(f'{base}contents/{q(path)}?ref={c["sha"]}', h)['content']).decode('utf-8')))
    return out


def pick_versions(hist):
    """第一版：08:30 前的最後一次；沒有就用遲交的第一次。第二版：標明第二版的最後一次。
    自動交卷兩版是兩個檔案；手動交的仍可能照舊寫在同一個檔案，所以看標頭和時間，不看檔名。"""
    hist = sorted(hist, key=lambda x: x[0])
    two = [x for x in hist if '二' in (ab.head(x[1], '版本') or '')]
    one = [x for x in hist if x not in two and (not two or x[0] < two[-1][0])]
    early = [x for x in one if x[0].strftime('%H:%M') <= ab.V1_END]
    return (early[-1] if early else one[0] if one else None), (two[-1] if two else None)


def orders_from(v1, v2):
    out, manual = [], []
    cut = v2[0].hour * 60 + v2[0].minute if v2 else 24 * 60
    for ver, v in ((1, v1), (2, v2)):
        if not v:
            continue
        start = v[0].hour * 60 + v[0].minute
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


def completeness(raw, day):
    """整盤每一分鐘都要是「有成交」或「確認沒成交」；回傳不完整的原因，完整回 None。"""
    if raw['error']:
        return raw['error']
    rows = [b for b in raw['m1'] if datetime.fromtimestamp(b[0], ab.TW).date() == day]
    if not rows:
        return '當天沒有 K 線'
    # 微台 13:30 前一定平倉；個股期 13:40 起是收盤集合競價，另外檢查有沒有收到收盤
    a, b = {'stock': (540, 810), 'micro_future': (525, 810)}.get(raw['kind'], (525, 820))
    t0 = datetime(day.year, day.month, day.day, tzinfo=ab.TW).timestamp()
    if raw['kind'] == 'stock_future' and (raw.get('feed_ts') or 0) < t0 + 825 * 60:
        return '沒有收到 13:45 收盤'
    s = list(ab.minute_states(rows, raw.get('cover'), t0 + a * 60, t0 + b * 60).values())
    out, miss = s.count('outage'), s.count('missing')
    return f'行情中斷 {out} 分鐘、缺資料 {miss} 分鐘' if out or miss else None


def run_day(runner, day):
    cfg, mk = runner.cfg, runner.market
    today = runner.clock().date()
    if day > today or (day == today and runner.clock().strftime('%H:%M') < ab.SETTLE_AT):
        raise ab.ArenaError('還沒收盤，不能讀四家作業')
    g, tok = cfg['github'], os.environ.get('ARENA_GITHUB_TOKEN', '')
    allp = {}
    for ai in cfg['ais']:
        paths = [f'{day}/{ai}.md', f'{day}/{ai}_v2.md'] if g.get('mode') == 'live' else [f'test/arena-bridge/{day}/{ai}_v{v}.md' for v in (1, 2)]
        v1, v2 = pick_versions([x for p in paths for x in history(g['repo'], g['branch'], p, day, token=tok)])
        allp[ai] = orders_from(v1, v2) + (bool(v1), bool(v2))
    folder = os.path.join(cfg['data_dir'], str(day))
    bar_file = os.path.join(folder, 'bars.json')
    saved = ab.load_json(bar_file, {})                          # 確認完整的 K 線存下來就固定，重算結果才會一樣
    need = sorted({(o['sec'], o['code']) for v in allp.values() for o in v[0]})
    todo, lack = [k for k in need if '|'.join(k) not in saved], {}
    if todo and day != today:
        lack = {k: '當天沒有存下完整 K 線，不能事後補算' for k in todo}
    elif todo:
        raws = {('現股當沖', r['id']): r for r in mk.stocks([c for s, c in todo if s == '現股當沖'])}
        fut = mk.futures([c for s, c in todo if s == '個股期'])
        raws['台指期規則', 'TMF'] = fut[0]
        raws.update({('個股期', r['underlying']): r for r in fut[1:]})
        for k in todo:
            why = completeness(raws[k], day)
            if why:
                lack[k] = why
            else:
                saved['|'.join(k)] = [b for b in raws[k]['m1'] if datetime.fromtimestamp(b[0], ab.TW).date() == day]
        ab.save_json(bar_file, saved)
    bars = {k: saved['|'.join(k)] for k in need if '|'.join(k) in saved}
    res = {}
    for ai, (orders, manual, h1, h2) in allp.items():
        why = [f'{s} {c}：{lack[s, c]}' for s, c in sorted({(o['sec'], o['code']) for o in orders} & set(lack))]
        why += [f'{len(manual)} 筆單要人工判定'] if manual else []
        why += [] if h1 or h2 else ['沒有作業']
        mg = cfg['settle']['margin']
        if any(o['sec'] == '台指期規則' and mg.get('TMF') is None or o['sec'] == '個股期' and mg.get('stock_future_rate') is None for o in orders):
            why.append('沒有設定當日原始保證金')
        usable = [o for o in orders if (o['sec'], o['code']) not in lack]
        sim = simulate(usable, bars, cfg['settle'], cfg['settle']['balances'])
        why += [n for n in sim['notes'] if '人工確認' in n]
        res[ai] = dict(sim, manual=manual, has_v1=h1, has_v2=h2, ready=not why, not_ready=why)
        if why:                                                 # 不完整就不給帳戶結果，避免被當成正式成績
            res[ai]['accounts'] = None
    ready = all(r['ready'] for r in res.values())
    out = dict(day=str(day), ready=ready, status='草稿，等主辦人確認' if ready else '資料不完整，不能結算',
               options={k: cfg['settle'][k] for k in ('fill', 'target')}, result=res)
    ab.save_json(os.path.join(folder, 'settle.json'), out)
    with open(os.path.join(folder, 'settle.md'), 'w', encoding='utf-8') as f:
        f.write(report(out))
    runner.log('info' if ready else 'warn', 'settled', day=str(day), ready=ready, reasons={a: r['not_ready'] for a, r in res.items() if not r['ready']})
    return dict(ready=ready, file='settle.md')


def report(o):
    L = [f'# {o["day"]} 結算（{o["status"]}）', '',
         f'進場價用 {o["options"]["fill"]}、停利用 {o["options"]["target"]}；帳戶用設定檔的起始餘額。']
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
    return '\n'.join(L) + '\n'
