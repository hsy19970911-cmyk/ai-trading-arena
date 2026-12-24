# -*- coding: utf-8 -*-
"""Windows 第一階段隔離驗收：Python 相容性、離線測試、GitHub 隔離寫檔、唯讀行情。

雙擊 stage1.cmd 執行，結果存成 stage1_report.txt（沒有價格、金鑰和帳戶資料，可以直接貼給審核）。
不安裝、不修改、不重開看盤程式；GitHub 只在測試分支的 test/arena-bridge/ 新建檔案。
"""
import base64, getpass, hashlib, io, os, platform, re, struct, sys, tempfile, time, unittest
from datetime import datetime

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import arena_bridge as ab

MIN_TESTS = 189                    # 少於這個數字＝測試沒有載入完整，不能算通過
REPORT = os.path.join(HERE, 'stage1_report.txt')
INFO = 'info'                      # 只是說明，不列入判定
MARK = {True: '通過', False: '未過', None: '未驗', INFO: '－－'}
LIVE = ('09:05', '13:20')          # 盤中即時性只在這段時間驗


def fingerprint():
    """程式檔的指紋，用來確認電腦上跑的是哪一版。"""
    h = hashlib.sha256()
    for f in ('arena_bridge.py', 'arena_settle.py', 'arena_tap.py', 'apply_' + 'tap_patch.py', 'stage1.py', 'stage2_prep.py'):
        with open(os.path.join(HERE, f), 'rb') as x:
            h.update(x.read().replace(b'\r\n', b'\n'))
    return h.hexdigest()[:12]


def verdict(rows):
    """有未過就是未過；沒有未過但還有沒驗到的，不能說全部通過。"""
    bad, todo = sum(ok is False for ok, _ in rows), sum(ok is None for ok, _ in rows)
    if bad:
        return 1, f'有 {bad} 項未過' + (f'，另有 {todo} 項還沒驗證' if todo else '')
    return (2, f'沒有未過，但還有 {todo} 項沒驗證，不算全部通過') if todo else (0, '全部通過')


def python_ok():
    bits = struct.calcsize('P') * 8
    return [(sys.version_info[:2] == (3, 14) and bits == 32 and os.name == 'nt', f'Python {platform.python_version()}，{bits} 位元，{platform.system()} {platform.release()}')]


def offline():
    buf = io.StringIO(); t = time.time()
    r = unittest.TextTestRunner(stream=buf).run(unittest.defaultTestLoader.discover(os.path.join(HERE, 'tests')))
    odd = [why for _, why in r.skipped if 'git' not in why]       # 只接受「沒裝 git」這種略過
    out = [(r.wasSuccessful() and r.testsRun >= MIN_TESTS and not odd, f'離線測試 {r.testsRun} 項，失敗 {len(r.failures)}，錯誤 {len(r.errors)}，略過 {len(r.skipped)}，{time.time() - t:.0f} 秒')]
    if r.testsRun < MIN_TESTS:
        out.append((False, f'應該至少有 {MIN_TESTS} 項，測試沒有載入完整'))
    out += [(False, f'不該略過：{w}') for w in odd]
    for case, tb in (r.failures + r.errors)[:15]:
        out.append((False, f'{case.id()}：{tb.strip().splitlines()[-1][:200]}'))
    return out


def github(cfg, sub=None):
    """真的呼叫 GitHub 寫檔 API：四家兩版、回讀，再證明 GitHub 會拒絕覆蓋。"""
    sub = sub or ab.Submitter(cfg, lambda *a, **k: None)
    rs = ab.submit_test(cfg, lambda *a, **k: None, sub)
    out = [(len(rs) == 8 and all(r['verified'] for r in rs), f'新建並回讀 {len(rs)} 個測試檔：{rs[0]["path"].rsplit("/", 1)[0]}/')]
    path, sha = rs[0]['path'], rs[0]['sha']
    try:
        sub.api('PUT', sub._rel(path), {'message': '[測試] 這次寫入應該被拒絕', 'branch': sub.branch, 'content': base64.b64encode('覆蓋測試'.encode()).decode()})
        out.append((False, 'GitHub 接受了對既有檔案的寫入！'))
    except ab.HttpError as e:
        out.append((e.code in (409, 422), f'對既有檔案再寫一次：GitHub 回 {e.code} 拒絕'))
    out.append((sub.read(path) == sha, '原檔內容沒有改變'))
    return out


def readable(q, day):
    """收盤或休市時只能確認「讀得到」：有價格、有 K 線；現股還要沒有缺資料、第一根是 09:00。
    大台的缺分鐘可能只是看盤程式當時沒開，所以收盤後不看；盤中由 fresh 把關。"""
    if day is None:
        return None                                               # 不知道是不是交易日，closed 不能當成通過
    ok = q['status'] in ('fresh', 'closed') and q['last'] is not None and bool(q['bars_1m'])
    return ok and (q['kind'] != 'stock' or not q['minutes']['missing'] + q['minutes']['outage'] and q['first_bar'][11:16] == '09:00')


def live_rows(shots, codes):
    """連續幾次快照都要即時，而且行情時間真的有往前走。"""
    out = []
    for kind, id_ in codes:
        qs = [next((q for q in s['quotes'] if (q['kind'], q['id']) == (kind, id_)), None) for s in shots]
        if None in qs:
            out.append((False, f'{id_} 沒有報價')); continue
        st, fresh = [q['status'] for q in qs], all(q['status'] == 'fresh' and q['usable'] for q in qs)
        ts = [q['source_time'] for q in qs]
        old = max((q['age_seconds'] for q in qs if q['age_seconds'] is not None), default=None)
        if None in ts:
            out.append((False, f'{id_} 即時性：有一次沒有行情時間')); continue
        back = any(b < a for a, b in zip(ts, ts[1:]))             # 每一筆都要跟前一筆比，中間倒退也不行
        ok = False if back or not fresh else True if ts[-1] > ts[0] else None
        out.append((ok, f'{id_} 即時性：{len(qs)} 次狀態={"/".join(st)}，最慢落後 {old} 秒，行情時間{"倒退了" if back else "有前進" if ts[-1] > ts[0] else "沒有前進"}（{"、".join(x[11:19] for x in ts)}）'))
    return out


def holiday(now, extra, query=ab.twse_json):
    """不管今天是不是週末，都真的連一次證交所。回傳 (報告列, 查到的資料或 None)。"""
    compat = []
    try:
        j = query(ab.holiday_url(now.year), lambda level, event, **k: compat.append(k.get('reason', event)))
        p = ab.Calendar.parse(j)
        ok = bool(p['closed']) and now.year in p['years']
        rows = [(ok, f'證交所實際查詢：{"成功" if ok else "有回應，但不是今年的資料"}，{"、".join(map(str, p["years"]))} 年，{len(p["closed"])} 個休市日'),
                (INFO, f'TLS：嚴格驗證沒過（{compat[-1]}），改用相容模式' if compat else 'TLS：通過嚴格憑證驗證')]
    except Exception as e:
        j, rows = None, [(False, f'證交所實際查詢：失敗，原因={e}')]
    d = now.date()
    why = '週末' if d.weekday() >= 5 else '設定檔的 extra_closed' if d.isoformat() in extra else ''
    rows.append((INFO, f'今天的判斷依據：{why}，沒有用到證交所資料' if why else '今天的判斷依據：證交所休市日清單'))
    return rows, j


def quotes(market, why=(), stocks=None, sleep=time.sleep, gap=35):
    """只報狀態，不印價格。微台、個股期要第二階段才有，這裡不列入通過與否。stocks=None 表示沒有富果 Key。"""
    s, out = market.build(), []
    day = s['trading_day']
    out.append((False if day is None else INFO, f'今天是不是交易日：{ {True: "是", False: "休市", None: "不能確定"}[day] }' + (f'，原因={why[-1]}' if day is None and why else '')))
    for q in s['quotes']:
        x = f'{q["id"]} 狀態={q["status"]} 行情時間={q["source_time"]} 1分K={len(q["bars_1m"])} 5分K={len(q["bars_5m"])} 第一根={(q["first_bar"] or "-")[11:16]} 最後一根={q["bars_1m"][-1]["start"][11:16] if q["bars_1m"] else ""} 時間超前={q["clock_lead_seconds"]}秒'
        x += f' 缺資料分鐘={q["minutes"]["missing"] + q["minutes"]["outage"]}' + (f' 原因={q["error"]}' if q['error'] else '')
        if q['kind'] in ('micro_future', 'stock_future'):
            out.append((INFO, '（第二階段才測）' + x))
        elif q['kind'] == 'stock' and stocks is None:
            out.append((None, f'{q["id"]} 沒有富果 Key，略過'))
        else:
            ok = readable(q, day) if not q['error'] else False
            out.append((ok, x + ('（休市日查不到，不能判定）' if ok is None else '')))
    hm = s['as_of'][11:16]
    if day is not True or not LIVE[0] <= hm < LIVE[1]:
        out.append((None, f'盤中即時性：現在不是交易日 {LIVE[0]}～{LIVE[1]}，還沒驗證'))
        return out
    shots = [s]
    for _ in range(2):
        sleep(gap); shots.append(market.build())
    codes = [('index_future', 'TX')] + [('stock', c) for c in stocks or ()]
    out += live_rows(shots, codes)
    if not stocks:
        out.append((None, '現股即時性：沒有富果 Key 或沒有設定股票，還沒驗證'))
    return out


class Probe(ab.Fugle):
    """留下富果原始資料，用來看最後一根 K 線。只留在記憶體。"""
    def __init__(self):
        super().__init__(); self.raw = {}

    def stock(self, code):
        self.raw[code] = r = super().stock(code)
        return r


def close_rows(raws, stocks, fetch=ab.twse_json):
    """收盤後：最後一根 K 線是不是 13:30、價格是否等於報價、是否等於證交所公布的正式收盤價（股票代號和日期都要相同）。只報相不相同，不印價格。"""
    tw = lambda x: datetime.fromtimestamp(x, ab.TW)
    done = {c: r for c, r in raws.items() if not r['error'] and r['m1'] and r['source_ts'] and tw(r['source_ts']).strftime('%H:%M') >= '13:30'}
    if not done:
        return [(INFO, '收盤驗證：還沒有收盤資料，13:35 以後再跑')]
    compat = []
    try:
        table, err = {r['Code']: r for r in fetch(ab.DAILY_CLOSE_URL, lambda level, event, **k: compat.append(k.get('reason', event)))}, ''
    except Exception as e:
        table, err = {}, f'{type(e).__name__}: {e}'
    tls = f'嚴格驗證沒過（{compat[-1]}），改用相容模式' if compat else '沒有連成功' if err else '通過嚴格憑證驗證'
    dates = '、'.join(sorted({str(r.get('Date')) for r in table.values()})[:3]) or '無'
    out = [(INFO, f'證交所每日收盤資料：{len(table)} 檔，資料日期 {dates}，TLS：{tls}' + (f'，查不到的原因={err}' if err else ''))]
    for c, r in sorted(done.items()):
        last, day = r['m1'][-1], tw(r['source_ts'])
        hm, same = tw(last[0]).strftime('%H:%M'), last[4] == r['last'] and last[5] > 0 and tw(last[0]).date() == day.date()
        o = table.get(c) or {}
        try:
            price = float(str(o['ClosingPrice']).replace(',', '')) if re.sub(r'\D', '', str(o['Date'])) in (f'{day.year - 1911}{day:%m%d}', f'{day:%Y%m%d}') else None
        except (KeyError, ValueError):
            price = None
        official = '查不到' if err else '還沒有這一天的資料' if price is None else '相同' if price == last[4] else '不同'
        ok = False if hm != '13:30' or not same or official == '不同' else None if price is None else True
        out.append((ok, f'{c} 收盤驗證（{day:%m/%d}）：最後一根 K 線 {hm}，和報價{"相同" if same else "不同"}，和證交所正式收盤價：{official}'))
    n = sum(ok is True for ok, _ in out)
    return out + [(INFO, f'三方核對（K 線、報價、證交所）一致：{n}/{len(stocks)} 檔')]


def clipboard():
    """只有使用者按 Ctrl+V 時才會讀剪貼簿。"""
    try:
        import tkinter
        w = tkinter.Tk(); w.withdraw()
        try:
            return w.clipboard_get()
        finally:
            w.destroy()
    except Exception:
        return ''


def read_hidden(prompt, getch=None, clip=clipboard):
    """隱藏輸入。Windows 內建的 getpass 按 Ctrl+V 只會收到一個控制字元，貼不進去，所以自己處理。"""
    if getch is None:
        if os.name != 'nt' or not sys.stdin.isatty():
            return re.sub(r'[\x00-\x20\x7f]', '', getpass.getpass(prompt))
        import msvcrt
        getch = msvcrt.getwch
    print(prompt, end='', flush=True)
    v = ''
    while True:
        c = getch()
        if c in '\r\n':
            break
        if c == '\x03':
            raise KeyboardInterrupt
        if c in '\x00\xe0':                                       # 方向鍵、Insert 等會送兩個字元，第二個丟掉
            getch()
        elif c == '\x16':
            v += clip()
        else:
            v = v[:-1] if c == '\b' else v + c
    print()
    return re.sub(r'[\x00-\x20\x7f]', '', v)


def wrong(name, v):
    """明顯不對的內容不送出去，也避免把 GitHub Token 送到富果。"""
    gh = v.startswith(('github_pat_', 'ghp_'))
    if name == 'ARENA_GITHUB_TOKEN':
        return '' if gh and len(v) >= 40 and v.isascii() else '這不是完整的 GitHub Token（開頭要是 github_pat_）'
    if gh:
        return '這是 GitHub Token，不是富果的 API Key'
    return '' if len(v) >= 16 and v.isascii() else '太短或含有中文，不像 API Key'


def ask(name, label, read=read_hidden):
    if os.environ.get(name, '').strip():
        return True
    for _ in range(5):
        try:
            v = read(f'{label}（按 Ctrl+V 或滑鼠右鍵貼上，再按 Enter；畫面不會顯示；沒有就直接按 Enter 略過）：')
        except EOFError:
            v = ''
        if not v:
            print('　沒有收到內容，這一項略過。')
            return False
        bad = wrong(name, v)
        if not bad:
            print(f'　收到了，共 {len(v)} 個字。')
            os.environ[name] = v                                  # 只留在這次執行的記憶體，不存檔
            return True
        print(f'　收到 {len(v)} 個字，但{bad}。請重新複製再貼一次。')
    return False


def main():
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(errors='replace')
    p = os.path.join(HERE, 'config.json')
    cfg = ab.scoped(ab.load_config(p if os.path.exists(p) else os.path.join(HERE, 'config.example.json')), 'test')
    if cfg['github']['branch'] in ('main', 'master'):
        raise SystemExit('設定檔的 branch 是 main，第一階段不能用')
    has_gh, has_fu = ask('ARENA_GITHUB_TOKEN', 'GitHub Token'), ask('FUGLE_API_KEY', '富果 API Key')
    out = REPORT
    if os.path.exists(out):
        os.remove(out)                                            # 中途失敗時，不會誤把上一次的報告當成這次的
    why = []

    def live():
        rows, j = holiday(ab.now_tw(), cfg['extra_closed'])

        def once(url):                                            # 判斷交易日用剛才查到的同一份，不再重查
            if j is None:
                raise ab.ArenaError('證交所查詢失敗')
            return j
        with tempfile.TemporaryDirectory() as tmp:
            cal = ab.Calendar(os.path.join(tmp, 'holidays.json'), cfg['extra_closed'], fetch=once, log=lambda *a, **k: why.append(k.get('error', '')))
            f = Probe()
            return rows + quotes(ab.Market(cfg, cal, lambda *a, **k: None, fugle=f), why, cfg['stocks'] if has_fu else None) + (close_rows(f.raw, cfg['stocks']) if has_fu else [])
    lines = [f'練蠱 Windows 第一階段驗收　{ab.now_tw():%Y-%m-%d %H:%M:%S}（台灣時間）　程式指紋 {fingerprint()}']
    every = []
    for title, fn in (('Python 相容性', python_ok), ('離線測試', offline),
                      ('GitHub 隔離寫檔 API', (lambda: github(cfg)) if has_gh else None), ('唯讀行情', live)):
        print(f'執行中：{title}…' + ('（交易日盤中要等一分多鐘）' if fn is live else ''), flush=True)
        try:
            if title.startswith('GitHub') and any(ok is False for ok, _ in every):
                rows = [(None, 'Python 相容性或離線測試沒過，所以不寫入 GitHub')]
            else:
                rows = fn() if fn else [(None, '沒有 Token，略過')]
        except Exception as e:
            rows = [(False, f'{type(e).__name__}: {e}')]
        lines += ['', f'【{title}】'] + [f'{MARK[ok]}　{ab.redact(x)}' for ok, x in rows]
        every += rows
    code, text = verdict(every)
    text = re.sub(re.escape(os.path.expanduser('~')), '~', '\n'.join(lines + ['', '結果：' + text]))
    with open(out, 'w', encoding='utf-8-sig') as f:
        f.write(text + '\n')
    print('\n' + text + '\n\n已存成 stage1_report.txt，請整份複製貼回來。')
    return code


if __name__ == '__main__':
    sys.exit(main())
