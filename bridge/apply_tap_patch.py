# -*- coding: utf-8 -*-
"""把 arena_tap 的 4 個掛勾加進 watch_tx.py。

    python apply_tap_patch.py <watch_tx.py>            只檢查並另存 watch_tx.patched.py，不動原檔
    python apply_tap_patch.py <watch_tx.py> --apply    備份原檔後套用
    python apply_tap_patch.py <watch_tx.py> --undo     拿掉掛勾

任何一個位置找不到、或出現超過一次，就整個放棄，不會套用一半。
"""
import os, shutil, sys
from datetime import datetime

TAG = '# [arena_tap]'
IMPORT = f'''try:                                 {TAG}
    import arena_tap                 {TAG}
except Exception as _e:              {TAG}
    print('比賽報價旁路沒載入（不影響看盤）：', _e)   {TAG}
    arena_tap = None                 {TAG}
'''


def _line_with(text, needle):
    hits = [l for l in text.splitlines(True) if needle in l]
    if len(hits) != 1:
        raise ValueError(f'「{needle}」出現 {len(hits)} 次，應該剛好 1 次；版本不同，請人工確認')
    return hits[0]


def _eol(line):
    return '\r\n' if line.endswith('\r\n') else '\n'


def patch(text):
    if TAG in text:
        raise ValueError('已經套用過了')
    out = text
    a = _line_with(out, 'health.install()')
    out = out.replace(a, a + IMPORT.replace('\n', _eol(a)))
    b = _line_with(out, 'p1_seen[s.bstrStockNo] = ')
    ind = b[:len(b) - len(b.lstrip())]
    out = out.replace(b, b + f'{ind}if arena_tap: arena_tap.on_quote(s, d)   {TAG}' + _eol(b))
    c = _line_with(out, 'if set(want) == set(p1[')
    ind = c[:len(c) - len(c.lstrip())]
    out = out.replace(c, f'{ind}_base = want; want = arena_tap.merge(want, p1) if arena_tap else want   {TAG}' + _eol(c) + c)
    e = _line_with(out, "p1.update(bad=key, tries=p1['tries'] + 1")
    ind = e[:len(e) - len(e.lstrip())]
    hook = "if arena_tap and arena_tap.recover(lambda l: _rc(skQ.SKQuoteLib_RequestStocks(1, ','.join(l))), p1, want, _base): return"
    out = out.replace(e, f'{ind}{hook}   {TAG}' + _eol(e) + e)
    compile(out, 'watch_tx.py', 'exec')
    return out


def unpatch(text):
    return ''.join(l for l in text.splitlines(True) if TAG not in l)


def main(argv):
    path = argv[0]
    with open(path, encoding='utf-8', newline='') as f:
        text = f.read()                      # newline=''：每一行原本的換行都保留
    out = unpatch(text) if '--undo' in argv else patch(text)
    if unpatch(out) != unpatch(text):
        raise SystemExit('自我檢查失敗，沒有寫檔')
    if '--apply' in argv or '--undo' in argv:
        bak = f'{path}.{datetime.now():%Y%m%d_%H%M%S}.bak'
        shutil.copy2(path, bak); dst = path
        with open(bak, encoding='utf-8', newline='') as f:
            if f.read() != text:
                raise SystemExit('備份和原檔不同，沒有動原檔')
        print('原檔備份：', bak)
    else:
        dst = os.path.splitext(path)[0] + '.patched.py'
    with open(dst + '.tmp', 'w', encoding='utf-8', newline='') as f:
        f.write(out)
    os.replace(dst + '.tmp', dst)
    print('完成：', dst)


if __name__ == '__main__':
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    try:
        main(sys.argv[1:])
    except ValueError as err:
        raise SystemExit(f'沒有套用：{err}')
