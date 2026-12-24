# -*- coding: utf-8 -*-
"""Windows 第二階段的準備：備份、掛勾相容性、還原演練。

雙擊 stage2_prep.cmd，選 watch_tx.py。預設是純靜態檢查：只分析文字，不執行看盤程式的任何一行。
只讀取原檔，修改都在副本上做；不重開看盤程式，也不連線。備份只留在這台電腦的 arena_backup 資料夾。
結果存成 stage2_prep_report.txt，沒有原始碼和金鑰。真正修改看盤程式不在這裡做，要主辦人另外同意。

動態模擬會執行 page1_sync 這個函式。限制過可用功能，但不是安全沙箱，所以要先人工看過那一版原始碼：
    python stage2_prep.py watch_tx.py --simulate <看過的那一版的指紋前 12 碼>
"""
import ast, builtins, contextlib, hashlib, io, os, re, shutil, sys, tempfile, textwrap, time, types
from datetime import datetime
from unittest import mock

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import apply_tap_patch as ap, arena_bridge as ab, arena_tap as tap, stage1

# 人工審核過的 12/22 版（檔案指紋 09c1067f36a2）裡，掛勾所在的兩個函式
REVIEWED = {'page1_sync': '4d01317c67ef', 'OnNotifyQuoteLONG': '2b67907f5276'}
INFO = stage1.INFO
SAFE = ('abs all any bool dict enumerate filter float frozenset getattr hasattr int isinstance len list map max min print range repr reversed round '
        'set sorted str sum tuple zip Exception ValueError KeyError TypeError IndexError AttributeError').split()


def sha(path):
    with open(path, 'rb') as f:
        return hashlib.sha256(f.read()).hexdigest()


def functions(text):
    text = text.replace('\r\n', '\n'); lines = text.split('\n')
    return {n.name: textwrap.dedent('\n'.join(lines[n.lineno - 1:n.end_lineno])) for n in ast.walk(ast.parse(text)) if isinstance(n, ast.FunctionDef)}


def shape(src):
    """函式原始碼的指紋：直接用文字算，只忽略換行格式和行尾空白。
    不用 ast.dump，因為各版 Python 的輸出不同，同一份檔案會被誤判成不同。"""
    return hashlib.sha256('\n'.join(l.rstrip() for l in src.strip().splitlines()).encode()).hexdigest()[:12]


def unreviewed(text):
    fs = functions(text)
    return [n for n, h in REVIEWED.items() if n not in fs or shape(fs[n]) != h]


def hook_places(text):
    """報價掛勾用到 s、d，訂閱掛勾用到 want、p1、skQ、_rc；確認在它們所在的函式真的有這些名稱。"""
    fs, every = functions(text), {n.id for n in ast.walk(ast.parse(text)) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)} | set(functions(text))
    out = []
    for call, local, outer in (('arena_tap.on_quote(', ('s', 'd'), ()), ('arena_tap.merge(', ('want',), ('p1',)), ('arena_tap.recover(', ('want', '_base'), ('p1', 'skQ', '_rc'))):
        src = min((s for s in fs.values() if call in s), key=len, default=None)
        if src is None:
            out.append(f'{call[10:-1]} 不在函式裡'); continue
        f = ast.parse(src).body[0]
        have = {a.arg for a in f.args.args} | {n.id for n in ast.walk(f) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
        out += [f'{call[10:-1]} 找不到 {n}' for n in local if n not in have] + [f'{call[10:-1]} 找不到 {n}' for n in outer if n not in have | every]
    return out


def simulate(orig, new):
    """拿真正的 page1_sync 原始碼配假群益元件執行。限制了可用功能，但不是安全沙箱：只能用在人工看過的版本。
    回傳 (掛勾後正常嗎, 說明) 的清單。"""
    clk = [datetime(2026, 12, 28, 10, 0, tzinfo=ab.TW).timestamp()]
    old, src = functions(orig)['page1_sync'], functions(new)['page1_sync']
    safe = {n: getattr(builtins, n) for n in SAFE}

    def now(*a):
        d = datetime.fromtimestamp(clk[0], ab.TW)
        return types.SimpleNamespace(strftime=lambda f: d.strftime(f), date=lambda: d.date(), hour=d.hour, minute=d.minute, second=d.second)

    def world(code, valid, t):
        reqs = []

        class SkQ:
            def SKQuoteLib_RequestStocks(self, page, key):
                ok = set(key.split(',')) <= valid; reqs.append((page, key, ok)); return 0 if ok else 3021
        codes = {'TSEA': 1, 'OTCA': 1, 'TX00': 1}
        g = dict(__builtins__=safe, time=types.SimpleNamespace(time=lambda: clk[0], strftime=lambda *a: time.strftime(*a)), datetime=types.SimpleNamespace(now=now), CODES=codes,
                 limitup=types.SimpleNamespace(universe=[], set_universe=lambda x: None), sf={'codes': []}, luf=types.SimpleNamespace(wanted_symbols=lambda: [], st={'pos': []}),
                 lg={'6123': 1}, disp={}, tp={'rows': []}, skQ=SkQ(), _rc=lambda r: r, _rcmsg=str, arena_tap=t,
                 p1={'sent': list(codes), 'luf': set(), 'day': '', 't': 0.0, 'bad': '', 'tries': 0, 'warn': set()})
        exec(code, g)
        return g, reqs

    def run(g, n):
        with contextlib.redirect_stdout(io.StringIO()):
            for _ in range(n):
                g['page1_sync'](); clk[0] += 11

    def approve(*cs):
        ab.Whitelist(tap.FEED).save([dict(code=c, approved=True, last_trading_day='2027-01-20') for c in cs]); tap._config()
    base = ['TSEA', 'OTCA', 'TX00', '6123']; valid = set(base) | {'TM01'}
    with tempfile.TemporaryDirectory() as tmp, mock.patch.object(tap, 'FEED', tmp), mock.patch.object(tap, 'now_fn', lambda: clk[0]), mock.patch.object(tap, 'start', lambda: None):
        tap._reset()
        try:
            same = []
            for v in (valid, valid - {'6123'}):                   # 全部有效、原有代碼被拒絕：兩種都要和原版一模一樣
                a, ra = world(old, v, None); run(a, 6)
                b, rb = world(src, v, None); run(b, 6)
                tap._s['off'] = True; c, rc = world(src, v, tap); run(c, 6); tap._s['off'] = False
                same.append(bool(ra) and ra == rb == rc and a['p1']['sent'] == b['p1']['sent'] == c['p1']['sent'])
            tap._reset(); approve('TM01'); g, r = world(src, valid, tap); run(g, 2); added = g['p1']['sent'] == base + ['TM01']
            approve('TM01', 'BAD1'); run(g, 5)
            back = g['p1']['sent'] == base + ['TM01'] and r[-1][1:] == (','.join(base + ['TM01']), True)
            once = sum('BAD1' in k for _, k, _ in r) == 1 and all('6123' in k for _, k, _ in r)
        finally:
            tap._reset()
    return [(all(same), '旁路沒載入或停用時，訂閱動作和原版完全相同'), (added, '啟用時只在原名單後面加上核准的代碼'),
            (back and once, '遇到壞代碼會立刻恢復原名單，而且不再重試')]


def cli(*args):
    """執行真正的套用／還原指令（只對副本）。"""
    with contextlib.redirect_stdout(io.StringIO()):
        ap.main(list(args))


def rehearse(path, backup_root, simulate_sha=''):
    before, stat = sha(path), os.stat(path)
    if os.path.basename(path).lower() != 'watch_tx.py':
        return [(False, '選到的檔案不是 watch_tx.py')]
    folder = os.path.join(backup_root, ab.now_tw().strftime('%Y%m%d_%H%M%S_%f')); os.makedirs(folder)
    bak = os.path.join(folder, 'watch_tx.py'); shutil.copy2(path, bak)
    out = [(sha(bak) == before, f'備份完成並回讀核對：arena_backup/{os.path.basename(folder)}/watch_tx.py（指紋 {before[:12]}）')]
    try:
        with open(bak, encoding='utf-8', newline='') as f:
            text = f.read()
        out.append((True, f'讀得到原始碼：{len(text.splitlines())} 行'))
        if ap.TAG in text:
            return out + [(False, '這份看盤程式已經有掛勾，先不要再套用')]
        try:
            new = ap.patch(text)
        except (ValueError, SyntaxError) as e:
            return out + [(False, f'掛勾位置不相容：{e}')]
        out.append((True, f'4 個掛勾位置都剛好找到 1 次，加了 {len(new.splitlines()) - len(text.splitlines())} 行，語法正確'))
        miss = hook_places(new)
        out.append((not miss, '掛勾用到的變數都存在' if not miss else '；'.join(miss)))
        diff = unreviewed(text)
        out.append((None if diff else True, f'和審核過的 12/22 版不同，要先人工檢查：{"、".join(n + " 指紋 " + (shape(functions(text)[n]) if n in functions(text) else "找不到") for n in diff)}' if diff else '掛勾所在的兩個函式和審核過的 12/22 版相同'))
        try:
            if not simulate_sha:
                out.append((INFO, '純靜態檢查，沒有執行看盤程式的任何程式碼'))
            elif len(simulate_sha) < 12 or not before.startswith(simulate_sha.lower()):
                out.append((False, '指定的指紋和這個檔案不同，沒有執行動態模擬'))
            else:
                out += simulate(text, new)
        except NameError as e:
            out.append((None, f'訂閱模擬：這一版多了模擬環境沒有的名稱 {e.name}，要補上才能驗證'))
        except Exception as e:
            out.append((None, f'訂閱模擬沒有跑完：{type(e).__name__}，要人工確認'))
        with tempfile.TemporaryDirectory() as tmp:                # 副本：套用 → 還原 → 再用備份檔蓋回
            c = os.path.join(tmp, 'watch_tx.py'); shutil.copy2(bak, c)
            cli(c, '--apply'); applied = sha(c)
            cli(c, '--undo')
            out.append((applied != before and sha(c) == before, '副本演練：套用後再拿掉掛勾，和原檔逐位元相同'))
            cli(c, '--apply'); shutil.copy2(bak, c)
            out.append((sha(c) == before, '副本演練：套用後直接用備份檔蓋回，和原檔逐位元相同'))
        side = os.path.join(os.path.dirname(path), 'arena_tap.py')
        out.append((not os.path.exists(side), '看盤資料夾裡還沒有 arena_tap.py，不會撞名' if not os.path.exists(side) else '看盤資料夾已經有 arena_tap.py，要先確認來源'))
    except UnicodeDecodeError:
        out.append((False, '原檔不是 UTF-8 編碼，不能套用'))
    finally:
        now = os.stat(path)
        out.append((sha(path) == before and (now.st_size, now.st_mtime_ns) == (stat.st_size, stat.st_mtime_ns), '原本的看盤程式沒有被改動'))
    return out


def choose():
    try:
        import tkinter
        from tkinter import filedialog
        w = tkinter.Tk(); w.withdraw(); w.attributes('-topmost', True)
        try:
            return filedialog.askopenfilename(title='選看盤程式 watch_tx.py（只讀取，不修改）', filetypes=[('watch_tx.py', 'watch_tx.py')])
        finally:
            w.destroy()
    except Exception:
        return input('把 watch_tx.py 拖進這個視窗，再按 Enter：')


def main(argv):
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(errors='replace')
    out = os.path.join(HERE, 'stage2_prep_report.txt')
    if os.path.exists(out):
        os.remove(out)
    argv, sim = list(argv), ''
    if '--simulate' in argv:
        i = argv.index('--simulate'); sim = (argv[i + 1:i + 2] or ['沒有給指紋'])[0]; del argv[i:i + 2]
    path = (argv[0] if argv else choose()).strip().strip('"')
    if not path or not os.path.isfile(path):
        print('沒有選到檔案，什麼都沒做。'); return 1
    print(f'執行中：備份、{"靜態檢查＋動態模擬" if sim else "純靜態檢查"}、還原演練（都在副本上）…', flush=True)
    try:
        rows = stage1.python_ok() + rehearse(path, os.path.join(HERE, 'arena_backup'), sim)
    except Exception as e:
        rows = [(False, f'{type(e).__name__}: {e}')]
    code, text = stage1.verdict(rows)
    head = f'練蠱 Windows 第二階段準備（{"含動態模擬" if sim else "純靜態"}）　{ab.now_tw():%Y-%m-%d %H:%M:%S}（台灣時間）　程式指紋 {stage1.fingerprint()}'
    text = '\n'.join([head, ''] + [f'{stage1.MARK[ok]}　{x}' for ok, x in rows] + ['', '結果：' + text, '這只是在副本上演練，看盤程式還沒有修改。'])
    text = re.sub(re.escape(os.path.expanduser('~')), '~', text)
    with open(out, 'w', encoding='utf-8-sig') as f:
        f.write(text + '\n')
    print('\n' + text + '\n\n已存成 stage2_prep_report.txt，請整份複製貼回來。')
    return code


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
