# -*- coding: utf-8 -*-
"""Windows 第一階段隔離驗收：Python 相容性、離線測試、GitHub 隔離寫檔、唯讀行情。

雙擊 stage1.cmd 執行，結果存成 stage1_report.txt（沒有價格、金鑰和帳戶資料，可以直接貼給審核）。
不安裝、不修改、不重開看盤程式；GitHub 只在測試分支的 test/arena-bridge/ 新建檔案。
"""
import base64, getpass, io, os, platform, re, struct, sys, time, unittest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import arena_bridge as ab


def python_ok():
    bits = struct.calcsize('P') * 8
    return [(sys.version_info[:2] == (3, 14) and bits == 32 and os.name == 'nt', f'Python {platform.python_version()}，{bits} 位元，{platform.system()} {platform.release()}')]


def offline():
    buf = io.StringIO(); t = time.time()
    r = unittest.TextTestRunner(stream=buf).run(unittest.defaultTestLoader.discover(os.path.join(HERE, 'tests')))
    out = [(r.wasSuccessful(), f'離線測試 {r.testsRun} 項，失敗 {len(r.failures)}，錯誤 {len(r.errors)}，略過 {len(r.skipped)}，{time.time() - t:.0f} 秒')]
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


def quotes(market, why=()):
    """只報狀態，不印價格。微台、個股期要第二階段才有，這裡不列入通過與否。"""
    s, out = market.build(), []
    out.append((s['trading_day'] is not None, f'證交所休市日查詢：{ {True: "今天是交易日", False: "今天休市", None: "查不到"}[s["trading_day"]] }' + (f'，原因={why[-1]}' if s['trading_day'] is None and why else '')))
    for q in s['quotes']:
        x = f'{q["id"]} 狀態={q["status"]} 行情時間={q["source_time"]} 1分K={len(q["bars_1m"])} 5分K={len(q["bars_5m"])} 第一根={(q["first_bar"] or "-")[11:16]} 時間超前={q["clock_lead_seconds"]}秒'
        x += f' 缺資料分鐘={q["minutes"]["missing"] + q["minutes"]["outage"]}' + (f' 原因={q["error"]}' if q['error'] else '')
        if q['status'] == 'closed' and s['trading_day'] is None:
            x += '（休市日查不到，所以先當成非交易時段）'
        later = q['kind'] in ('micro_future', 'stock_future')
        out.append((None if later else q['status'] in ('fresh', 'closed') and q['last'] is not None, ('（第二階段才測）' if later else '') + x))
    out.append((None, '盤中即時性：' + ('現股、大台都是 fresh' if all(q['usable'] for q in s['quotes'] if q['kind'] in ('index_future', 'stock')) else '還沒驗證，要在交易日 09:05～13:20 再跑一次')))
    return out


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
    why = []

    def live():
        cal = ab.Calendar(os.path.join(cfg['data_dir'], 'holidays.json'), cfg['extra_closed'], log=lambda *a, **k: why.append(k.get('error', '')))
        return quotes(ab.Market(cfg, cal, lambda *a, **k: None), why)
    lines = [f'練蠱 Windows 第一階段驗收　{ab.now_tw():%Y-%m-%d %H:%M:%S}（台灣時間）']
    bad = skip = 0
    for title, fn in (('Python 相容性', python_ok), ('離線測試', offline),
                      ('GitHub 隔離寫檔 API', (lambda: github(cfg)) if has_gh else None),
                      ('唯讀行情' + ('' if has_fu else '（沒有富果 Key，現股會未過）'), live)):
        print(f'執行中：{title}…', flush=True)
        try:
            rows = fn() if fn else [(None, '沒有 Token，略過')]
            skip += fn is None
        except Exception as e:
            rows = [(False, f'{type(e).__name__}: {e}')]
        lines += ['', f'【{title}】'] + [f'{ {True: "通過", False: "未過", None: "－－"}[ok] }　{ab.redact(x)}' for ok, x in rows]
        bad += sum(ok is False for ok, _ in rows)
    lines += ['', f'結果：{"有 %d 項未過" % bad if bad else "還有略過的項目" if skip else "全部通過"}']
    text = re.sub(re.escape(os.path.expanduser('~')), '~', '\n'.join(lines))
    with open(os.path.join(HERE, 'stage1_report.txt'), 'w', encoding='utf-8-sig') as f:
        f.write(text + '\n')
    print('\n' + text + '\n\n已存成 stage1_report.txt，請整份複製貼回來。')
    return 1 if bad or skip else 0


if __name__ == '__main__':
    sys.exit(main())
