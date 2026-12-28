#!/usr/bin/env python3
"""Gemini 自動交卷（第一版／第二版）。主辦人批准前只用 workflow_dispatch 手動跑；預設寫隔離路徑。

流程：交易日與時間窗 → 抓行情（只用已驗證的免費來源，查不到寫「待確認」）→ 叫 Gemini 寫計畫
     → 固定格式與規則檢查（不合格重試一次，仍不合格就不交，留給手動備援）→ 用 GitHub API 交卷（第一版只新建、第二版
     以第一版的檔案版本做條件更新）→ 回讀核對內容、取得 commit SHA 與台北時間。
不讀其他參賽者當天的檔案：只讀 題目.md、自己的 gemini.md、前一交易日的 成績與檢討.md（題目第十節允許）。
第二版：第一版裡「無法證明還沒觸發」的單一律原文保留，Gemini 只能改還沒觸發的單或新增。

用法：python gemini_submit.py --edition 1|2 [--mode isolated|production] [--now 2026-12-28T08:10] [--dry-run]
環境變數：GEMINI_API_KEY、FUGLE_API_KEY（可無）、GH_TOKEN、REPOSITORY、RUN_ID、GITHUB_STEP_SUMMARY（可無）
"""
import argparse, base64, json, math, os, re, sys
from datetime import date, datetime, timedelta, timezone
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError, URLError
from urllib.parse import quote

TW = timezone(timedelta(hours=8))
HERE = os.path.dirname(os.path.abspath(__file__))
MODEL = 'gemini-3.5-flash-lite'                 # 沿用既有測試通過的免費模型；不開搜尋工具（可能另計費）
WRITE_GUARD_SECONDS = 45
MAX_CALLS = 3                                   # 每次執行最多呼叫 Gemini 次數（候選＋計畫＋一次重試）
WINDOWS = {1: ((8, 0), (8, 30)), 2: ((9, 15), (9, 30))}
BANNED = {'2330', '2454', '2317', '2308', '3711'}
CAL_RANGE = (date(2026, 1, 1), date(2027, 12, 31))


class Refuse(Exception):
    """拒絕交卷（不是程式錯誤）：時間窗、非交易日、資料或格式不合。"""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


OPENER = build_opener(NoRedirect())


def http_json(url, headers=None, payload=None, method=None, timeout=40):
    h = {'Accept': 'application/json', **(headers or {})}
    data = None
    if payload is not None:
        h['Content-Type'] = 'application/json'; data = json.dumps(payload).encode()
    with OPENER.open(Request(url, headers=h, data=data, method=method), timeout=timeout) as r:
        return r.status, json.load(r)


# ---------------- 交易日 ----------------
def holidays():
    out = set()
    for f in ('holidays_tw_2026.txt', 'closures_tw_2026.txt', 'holidays_tw_2027.txt'):
        with open(os.path.join(HERE, 'gemini_calendar', f), encoding='utf-8') as source:
            for line in source:
                line = line.split('#')[0].strip()
                if line:
                    out.add(datetime.strptime(line.replace('-', '')[:8], '%Y%m%d').date())
    return out


def is_trading_day(d, hol=None):
    if not (CAL_RANGE[0] <= d <= CAL_RANGE[1]):
        raise Refuse(f'{d} 超出交易日曆有效區間 {CAL_RANGE[0]}～{CAL_RANGE[1]}，不交卷')
    return d.weekday() < 5 and d not in (hol if hol is not None else holidays())


def prev_trading_day(d, hol=None):
    hol = hol if hol is not None else holidays()
    x = d - timedelta(days=1)
    for _ in range(15):
        if is_trading_day(x, hol):
            return x
        x -= timedelta(days=1)
    raise Refuse('找不到前一交易日')


def check_window(now, edition):
    (h1, m1), (h2, m2) = WINDOWS[edition]
    a, b = now.replace(hour=h1, minute=m1, second=0, microsecond=0), now.replace(hour=h2, minute=m2, second=0, microsecond=0)
    if not (a <= now < b):
        raise Refuse(f'第{edition}版只能在 {a:%H:%M}–{b:%H:%M} 交，現在 {now:%H:%M:%S}，不交卷（不事後補交）')


# ---------------- 行情（查不到就待確認） ----------------
def taifex_daily(today, prev):
    """期交所 OpenAPI 每日行情：只有日報，不是即時。回傳 (文字, 原始)。"""
    try:
        _, recs = http_json('https://openapi.taifex.com.tw/v1/DailyMarketReportFut')
    except (HTTPError, URLError, TimeoutError, OSError, ValueError) as e:
        return '台指期日盤／夜盤收盤：待確認（期交所 OpenAPI 讀取失敗）', None
    rows = []
    for r in recs if isinstance(recs, list) else []:
        if r.get('Contract') != 'TX' or not re.fullmatch(r'[0-9]{6}', str(r.get('ContractMonth(Week)', ''))):
            continue
        try:
            d = datetime.strptime(str(r['Date']).replace('/', '').replace('-', ''), '%Y%m%d').date()
            last = float(str(r['Last']).replace(',', ''))
        except (KeyError, ValueError):
            continue
        rows.append((d, str(r['ContractMonth(Week)']), str(r.get('TradingSession', '')), last))
    if not rows:
        return '台指期日盤／夜盤收盤：待確認（期交所日報沒有可用資料）', None
    near = min({m for _, m, _, _ in rows})
    out = []
    for d, m, s, last in sorted(rows):
        if m == near and prev <= d <= today and math.isfinite(last) and last > 0:
            out.append(f'台指期 {m} {s}（交易日 {d}）收 {last:g}')
    if not out:
        latest = max(d for d, *_ in rows)
        return f'台指期日盤／夜盤收盤：待確認（期交所日報最新交易日 {latest}，不是 {prev}）', None
    return '；'.join(out) + '（期交所 OpenAPI 每日行情，非即時）', out


def fugle(path):
    key = os.environ.get('FUGLE_API_KEY', '').strip()
    if not key:
        raise OSError('沒有 FUGLE_API_KEY')
    return http_json('https://api.fugle.tw/marketdata/v1.0/stock/intraday/' + path, {'X-API-KEY': key})[1]


def stock_info(code, today, edition):
    """昨收（第一版）；第二版加 09:00 後 5 分 K。失敗回 None，由呼叫端寫待確認。"""
    try:
        q = fugle('quote/' + code)
        if q.get('symbol') != code or not isinstance(q.get('previousClose'), (int, float)) or q['previousClose'] <= 0:
            return None
        qd = datetime.strptime(q['date'], '%Y-%m-%d').date()
        info = dict(code=code, name=q.get('name', ''), prev_close=q['previousClose'], quote_date=str(qd))
        if qd != today or not math.isfinite(info['prev_close']):
            return None  # previousClose on stale day is not today's previous close
        if edition == 2 and qd == today:
            c = fugle(f'candles/{code}?timeframe=5')
            bars = []
            for row in c.get('data', []):
                t = datetime.fromisoformat(row['date']).astimezone(TW)
                if t.date() == today:
                    bars.append(f"{t:%H:%M} O{row['open']} H{row['high']} L{row['low']} C{row['close']} V{row['volume']}")
            info['bars5'] = bars[-6:]
        return info
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, KeyError, TypeError):
        return None


# ---------------- Gemini ----------------
class Gemini:
    def __init__(self, key=None, caller=None):
        self.key = key if key is not None else os.environ.get('GEMINI_API_KEY', '').strip()
        self.calls = 0
        self.caller = caller

    def ask(self, prompt):
        if self.calls >= MAX_CALLS:
            raise Refuse(f'Gemini 呼叫已達本次上限 {MAX_CALLS} 次')
        self.calls += 1
        if self.caller:
            return self.caller(prompt)
        if not self.key:
            raise Refuse('沒有 GEMINI_API_KEY')
        try:
            _, d = http_json(f'https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent',
                             {'x-goog-api-key': self.key},
                             {'contents': [{'parts': [{'text': prompt}]}], 'generationConfig': {'maxOutputTokens': 6000, 'temperature': 0.4}},
                             timeout=90)
        except HTTPError as e:
            raise Refuse(f'Gemini API HTTP {e.code}' + ('（額度用完或限流）' if e.code == 429 else ''))
        except (URLError, TimeoutError, OSError) as e:
            raise Refuse(f'Gemini API 連線失敗：{e}')
        try:
            return ''.join(p.get('text', '') for p in d['candidates'][0]['content']['parts'] if not p.get('thought'))
        except (KeyError, IndexError, TypeError):
            raise Refuse('Gemini 回應格式不符')


def strip_fence(t):
    m = re.search(r'```(?:\w+)?\n(.*?)```', t, re.S)
    return (m.group(1) if m else t).strip() + '\n'


# ---------------- 計畫檢查 ----------------
ORDER_FIELDS = ('進場條件', '停損', 'T1', 'T2', '失效條件', '理由')
TX_FIELDS = ('條件', '動作', '停損', '出場', '失效條件', '理由')


def sections(text):
    """切出 台指期規則／個股期／現股當沖 三段的單。回傳 {段名: [ {欄位: 值, '_raw': 原文} ]}。"""
    out = {'台指期規則': [], '個股期': [], '現股當沖': []}
    cur = None
    for line in text.splitlines():
        s = line.rstrip()
        key = s.strip().rstrip(':：')
        if s and not s.startswith(' ') and key in out:
            cur = key; continue
        if s and not s.startswith(' ') and re.match(r'^[^\s:：]+[:：]', s):
            cur = None; continue
        if cur is None or not s.strip():
            continue
        m = re.match(r'^\s*-\s*([^:：]+)[:：]\s*(.*)$', s)
        if m:
            out[cur].append({m.group(1).strip(): m.group(2).strip(), '_raw': [s]}); continue
        m = re.match(r'^\s+([^:：\-][^:：]*)[:：]\s*(.*)$', s)
        if m and out[cur]:
            out[cur][-1][m.group(1).strip()] = m.group(2).strip(); out[cur][-1]['_raw'].append(s)
    return out


def validate(text, today, edition, prev_close):
    """回傳問題清單（空＝通過）。只檢查能機械判定的規則，不評斷好壞。"""
    bad = []
    head = {}
    for line in text.splitlines():
        m = re.match(r'^([^\s:：]+)[:：]\s*(.*)$', line)
        if m:
            head.setdefault(m.group(1), m.group(2))
    if not head.get('版本', '').startswith(f'第{"一" if edition == 1 else "二"}版'):
        bad.append(f'「版本:」必須是第{"一" if edition == 1 else "二"}版')
    if head.get('日期', '').strip() != str(today):
        bad.append(f'「日期:」必須是 {today}')
    if head.get('AI', '').strip() != 'Gemini':
        bad.append('「AI:」必須是 Gemini')
    if head.get('大盤看法', '').strip() not in ('偏多', '偏空', '盤整'):
        bad.append('大盤看法只能填 偏多／偏空／盤整')
    if not re.fullmatch(r'[1-5]', head.get('信心', '').strip()):
        bad.append('信心要填 1–5')
    for k in ('昨收資料', '參考昨天'):
        if k not in head:
            bad.append(f'缺少「{k}:」')
    if edition == 2 and not text.lstrip().startswith('修改紀錄'):
        bad.append('第二版最上面要先寫「修改紀錄」')
    sec = sections(text)
    for o in sec['台指期規則']:
        miss = [f for f in TX_FIELDS if not o.get(f)]
        if miss:
            bad.append(f'台指期規則缺 {miss}')
        if o.get('動作') and o['動作'] not in ('做多', '做空', '平倉', '反手'):
            bad.append(f'台指期動作不合法：{o["動作"]}')
    for name, cap in (('個股期', 3), ('現股當沖', 5)):
        side = {'做多': 0, '做空': 0}
        for o in sec[name]:
            code = re.sub(r'\D', '', o.get('代號', ''))[:6]
            if not code:
                bad.append(f'{name} 有單沒寫代號'); continue
            if code in BANNED:
                bad.append(f'{name} {code} 是市值前 5 名，禁止交易')
            d = o.get('方向', '')
            if d in side:
                side[d] += 1
            else:
                bad.append(f'{name} {code} 方向要寫 做多／做空')
            miss = [f for f in ORDER_FIELDS if not o.get(f)]
            if miss:
                bad.append(f'{name} {code} 缺 {miss}')
            if not re.search(r'\d{1,2}:\d{2}|\d', o.get('進場條件', '')):
                bad.append(f'{name} {code} 進場條件沒有明確價格或時間')
            pc = prev_close.get(code)
            if pc is None:
                bad.append(f'{name} {code} 查不到昨收，不能下單（不可自編價格）')
            else:
                for f in ('進場條件', '停損', 'T1', 'T2'):
                    v_txt = o.get(f, '').replace(',', '')
                    v_txt = re.sub(r'(?<!\d)([01]?\d|2[0-3]):[0-5]\d', ' ', v_txt)                       # 時間
                    v_txt = re.sub(r'\d+(?:\.\d+)?\s*(?:分|檔|點|%|％|口|張|日|天|根|倍|次|元以內)', ' ', v_txt)  # 不是價格的數字
                    for x in re.findall(r'\d+(?:\.\d+)?', v_txt):
                        v = float(x)
                        if v >= pc * 0.5 and not (pc * 0.85 <= v <= pc * 1.15):
                            bad.append(f'{name} {code} {f} 價格 {v:g} 離昨收 {pc:g} 超過 ±15%（疑似自編）')
        for k, n in side.items():
            if n > cap:
                bad.append(f'{name} {k} {n} 檔，超過 {cap} 檔')
    if '待確認' not in text and not prev_close:
        bad.append('沒有任何可驗證行情卻沒寫「待確認」')
    return bad

def plan_identity(text, day, edition):
    if not isinstance(text, str):
        return False
    for key, want in (('版本', '第一版' if edition == 1 else '第二版'), ('日期', str(day)), ('AI', 'Gemini')):
        matches = re.findall(rf'(?m)^{key}[:：]\s*([^\r\n]+)$', text)
        if len(matches) != 1 or matches[0].strip() != want:
            return False
    return True


def trade_sections_text(text):
    # Preserve complete raw section bodies, including multiline text and blank lines.
    # Refuse absent, repeated or reordered headings instead of treating missing orders as empty.
    names = ('台指期規則', '個股期', '現股當沖')
    matches = list(re.finditer(r'(?m)^(台指期規則|個股期|現股當沖)[:：][^\r\n]*$', text))
    if [m.group(1) for m in matches] != list(names):
        raise Refuse('交易區段缺少、重複或順序不符')
    return tuple(text[m.start():matches[i+1].start() if i+1<len(matches) else len(text)].strip()
                 for i,m in enumerate(matches))


# ---------------- 第二版：已觸發保護 ----------------
def times_in(s):
    return [(int(h), int(m)) for h, m in re.findall(r'(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)', s)]


def provably_untriggered(order, now):
    """只有進場條件提到的每個時間都晚於現在，才算「可以證明還沒觸發」。其他一律視為可能已觸發。"""
    ts = times_in(order.get('進場條件', '') or order.get('條件', ''))
    return bool(ts) and all((h, m) > (now.hour, now.minute) for h, m in ts)


def protect_v2(v1, v2, now):
    """第一版中可能已觸發的單，原文換回第二版裡（被刪的補回）。回傳 (新文字, 保留清單)。"""
    s1, keep = sections(v1), []
    out = v2
    for name in s1:
        for o in s1[name]:
            if provably_untriggered(o, now):
                continue
            raw = '\n'.join(o['_raw'])
            ident = o.get('代號') or o.get('條件', '')
            keep.append(f'{name} {ident}')
            if raw in out:
                continue
            # 移除第二版裡同代號（或同條件）的版本，再把第一版原文放回該段
            s2 = sections(out)
            for o2 in s2[name]:
                if (o.get('代號') and o2.get('代號') == o.get('代號')) or (not o.get('代號') and o2.get('條件') == o.get('條件')):
                    out = out.replace('\n'.join(o2['_raw']) + '\n', '', 1)
            out = re.sub(rf'(^{name}[:：][^\n]*\n)', lambda m: m.group(1) + raw + '\n', out, count=1, flags=re.M)
    return out, keep


# ---------------- GitHub 交卷 ----------------
class GitHub:
    def __init__(self, repo, token, branch='main'):
        self.repo, self.token, self.branch = repo, token, branch
        self.h = {'Authorization': 'Bearer ' + token, 'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28'}

    def get(self, path):
        try:
            _, d = http_json(f"https://api.github.com/repos/{self.repo}/contents/{quote(path, safe='/')}?ref={quote(self.branch, safe='')}", self.h)
            return base64.b64decode(d['content']).decode('utf-8'), d['sha']
        except HTTPError as e:
            if e.code == 404:
                return None, None
            raise

    def put(self, path, body, message, sha=None):
        p = {'message': message, 'content': base64.b64encode(body.encode()).decode(), 'branch': self.branch}
        if sha:
            p['sha'] = sha
        try:
            st, d = http_json(f"https://api.github.com/repos/{self.repo}/contents/{quote(path, safe='/')}", self.h, p, 'PUT')
        except HTTPError as e:
            raise Refuse(f'GitHub 寫入失敗 HTTP {e.code}' + ('（檔案已被別人改過或已存在，不覆蓋）' if e.code in (409, 422) else ''))
        except (URLError, TimeoutError, OSError, ValueError) as e:
            raise Refuse('GitHub 寫入結果未知，禁止自動重試；先核對該選手路徑與 commit') from e
        try:
            if st not in (200,201):
                raise ValueError('unexpected HTTP status')
            return d['commit']['sha'], d['content']['sha'], d['commit'].get('committer', {}).get('date')
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            raise Refuse('GitHub 寫入回執不完整，禁止自動重試；先核對 commit') from e


def _write_time(started, edition, clock, production, ignore_window=False):
    fresh = clock() if clock else started
    if fresh.tzinfo is None:
        raise Refuse('寫入時鐘沒有時區')
    fresh = fresh.astimezone(TW)
    if fresh.date() != started.date():
        raise Refuse('生成期間日期已改變，不交卷')
    if production or not ignore_window:
        check_window(fresh, edition)
    if production:
        (h, m) = WINDOWS[edition][1]
        deadline = fresh.replace(hour=h, minute=m, second=0, microsecond=0)
        if (deadline - fresh).total_seconds() < WRITE_GUARD_SECONDS:
            raise Refuse('距截止不足45秒，防止網路延遲造成逾時，不交卷')
    return fresh


def frozen_first(gh, path, edition, day):
    old, sha = gh.get(path)
    if edition == 1:
        if old is not None or sha is not None:
            raise Refuse('第一版已存在，不覆蓋')
        return None, None
    if not old or not sha or not plan_identity(old, day, 1):
        raise Refuse('第二版必須有可核實的同日 Gemini 第一版；缺交、已是第二版或不符者一律拒絕')
    trade_sections_text(old)  # no missing/ambiguous blocks
    return old, sha


def submit(gh, path, body, edition, now, *, expected_sha=None, clock=None, production=False, ignore_window=False):
    if production and clock is None:
        raise Refuse('production 必須使用真實時鐘')
    if not plan_identity(body, now.date(), edition):
        raise Refuse('提交原文日期、版本或 AI 不符')
    old, old_sha = frozen_first(gh, path, edition, now.date())
    if edition == 2:
        if not expected_sha or old_sha != expected_sha:
            raise Refuse('第一版自生成起已改變，拒絕覆蓋')
        if trade_sections_text(old) != trade_sections_text(body):
            raise Refuse('第二版保守閘門：僅允許原交易區段完全不變，拒絕覆蓋')
    current = _write_time(now, edition, clock, production, ignore_window)
    msg = f'Gemini 自動交卷 第{"一" if edition == 1 else "二"}版 {current:%Y-%m-%d %H:%M} 台北'
    commit, blob, when = gh.put(path, body, msg, expected_sha if edition == 2 else None)
    # A successful PUT is an irreversible fact; never report it as unwritten if readback/time fails.
    result = dict(path=path, commit=commit, blob=blob, committed_tw='待確認', result='written_unverified')
    try:
        back, back_sha = gh.get(path)
        if back != body or back_sha != blob:
            result['reason'] = '寫入已發生，但回讀不一致；勿重試或覆蓋'
            return result
        t = datetime.fromisoformat(when.replace('Z', '+00:00')).astimezone(TW) if when else None
        if t is None or not when or not datetime.fromisoformat(when.replace('Z', '+00:00')).tzinfo:
            result['reason'] = '寫入已發生，但無可信 commit 時間'
            return result
        result['committed_tw'] = t.strftime('%Y-%m-%d %H:%M:%S')
        if production:
            if t.date() != now.date() or t < current - timedelta(seconds=5):
                result['reason'] = '實際 commit 日期或時間早於本次提交不符，主辦人裁定'
                return result
            try:
                check_window(t, edition)
            except Refuse:
                result['reason'] = '實際 commit 超出時間窗，主辦人裁定；不得重試、補寫或回填'
                return result
        result['result'] = 'submitted' if production else 'isolated_verified'
        return result
    except (HTTPError, URLError, TimeoutError, OSError, Refuse, ValueError, TypeError, AttributeError, KeyError) as exc:
        result['reason'] = '寫入已發生，讀回或時間檢查失敗；主辦人核對，不重試'
        return result


# ---------------- 主流程 ----------------
PROMPT_RULES = """你是 Gemini，參加「台股 AI 交易比賽」。以下是完整題目與規則，必須完全遵守：
=====題目.md=====
{rules}
=====題目結束=====
今天是 {today}（台北時間），現在 {now}。前一交易日 {prev}。
下面是程式剛查到的資料（含資料時間）。**只能使用這些數字；沒有的數字一律寫「待確認」，不可自己編**（你的訓練資料不是今天的行情）：
{data}
{extra}
只輸出題目「格式」那一段的 Markdown 內容本身，不要加其他段落、不要加程式碼框。
「版本:」寫 {ver}，「日期:」寫 {today}，「AI:」寫 Gemini。"""


def build(args, now, gem, gh, readfile):
    today = now.date()
    hol = holidays()
    if not is_trading_day(today, hol):
        raise Refuse(f'{today} 不是交易日，不交卷')
    if args.mode == 'production' or not args.ignore_window:
        check_window(now, args.edition)
    prev = prev_trading_day(today, hol)
    rules = readfile('題目.md')
    if rules is None:
        raise Refuse('讀不到 題目.md')
    review = readfile(f'{prev}/成績與檢討.md')
    fut_txt, _ = taifex_daily(today, prev)
    data = [f'- 查詢時間 {now:%Y-%m-%d %H:%M} 台北', f'- {fut_txt}',
            '- 前一交易日加權指數收盤：待確認（本流程沒有已驗證的指數來源）',
            '- 美股四大指數、費半、台積電 ADR：待確認（本流程不連外部搜尋，避免額外費用）',
            '- 今日重要新聞：待確認']
    extra = f'前一交易日 成績與檢討.md：\n{review}' if review else '前一交易日 成績與檢討.md：尚未產生（「參考昨天」寫「無」）'
    v1 = None
    if args.edition == 2:
        v1 = readfile(args.path)
        if not plan_identity(v1, today, 1):
            raise Refuse('缺同日第一版，或已交第二版；不呼叫 Gemini、不交卷')
        trade_sections_text(v1)
        extra += f'\n\n你今天的第一版：\n{v1}\n本階段只驗保守第二版：由你自行寫修改紀錄與更新行情備註，三個交易區段逐字原樣保留，不新增、刪除或改動任何交易單。'
    # 第一步：候選股票（只要代號），再查真實昨收
    cand = gem.ask(PROMPT_RULES.format(rules=rules, today=today, now=f'{now:%H:%M}', prev=prev, data='\n'.join(data), extra=extra,
                                       ver='第一版' if args.edition == 1 else '第二版') +
                   '\n\n先不要寫計畫。只列出你想考慮的個股（最多 10 檔，有個股期才可做股期；禁止市值前 5 名），每行一個 4 位數代號，不要其他文字；不考慮個股就輸出 NONE。')
    codes = [c for c in dict.fromkeys(re.findall(r'(?<!\d)(\d{4})(?!\d)', cand)) if c not in BANNED][:10]
    if v1:
        # Existing V1 symbols take priority for market data. Never re-price an old order.
        old_codes = [o.get('代號', '') for k in ('個股期', '現股當沖') for o in sections(v1)[k]]
        codes = list(dict.fromkeys([c for c in old_codes if re.fullmatch(r'\d{4}', c) and c not in BANNED] + codes))[:10]
    prev_close = {}
    for c in codes:
        info = stock_info(c, today, args.edition)
        if info:
            prev_close[c] = info['prev_close']
            line = f"- {c} {info['name']} 昨收 {info['prev_close']}（富果報價 {info['quote_date']}）" + (f"；{info['note']}" if info.get('note') else '')
            if info.get('bars5'):
                line += '；今日 5 分 K：' + ' | '.join(info['bars5'])
            data.append(line)
        else:
            data.append(f'- {c}：昨收待確認（富果查詢失敗或沒有金鑰）→ 這檔不可以下單')
    base = PROMPT_RULES.format(rules=rules, today=today, now=f'{now:%H:%M}', prev=prev, data='\n'.join(data), extra=extra,
                               ver='第一版' if args.edition == 1 else '第二版')
    text, problems = None, []
    for attempt in range(2):
        prompt = base if attempt == 0 else base + '\n\n上一次輸出有這些問題，請整份重寫修正：\n- ' + '\n- '.join(problems)
        text = strip_fence(gem.ask(prompt))
        keep = []
        problems = validate(text, today, args.edition, prev_close)
        if not plan_identity(text, today, args.edition):
            problems.append('日期、版本、AI 必須唯一且完全正確')
        try:
            sections_raw = trade_sections_text(text)
            if v1:
                if sections_raw != trade_sections_text(v1):
                    problems.append('三個交易區段必須逐字保留第一版，不能新增、刪除或修改任何交易')
                else:
                    keep = ['全部交易區段原文保留']
        except Refuse as exc:
            problems.append(str(exc))
        if not problems:
            return text, dict(prev=str(prev), codes=codes, prev_close=prev_close, kept_from_v1=keep, gemini_calls=gem.calls)
    raise Refuse('Gemini 計畫兩次都沒通過格式檢查，不交卷（請用手動備援）：' + '；'.join(problems[:8]))


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--edition', type=int, choices=(1, 2), required=True)
    ap.add_argument('--mode', choices=('isolated', 'production'), default='isolated')
    ap.add_argument('--now', help='只限 isolated：模擬時間 2026-12-28T08:10')
    ap.add_argument('--test-id', help='只限 isolated：兩版共用、明確指定的隔離批次 ID')
    ap.add_argument('--ignore-window', action='store_true', help='只限 isolated：不檢查時間窗')
    ap.add_argument('--dry-run', action='store_true', help='不寫 GitHub，只印出計畫')
    a = ap.parse_args(argv)
    if a.mode == 'production' and (a.now or a.ignore_window or a.test_id):
        raise SystemExit('production 不可以模擬時間或略過時間窗或用測試 ID')
    if a.mode == 'isolated' and not re.fullmatch(r'[A-Za-z0-9_-]{1,48}', a.test_id or ''):
        raise SystemExit('isolated 兩版必須明確指定同一 test-id，不可自動使用不同 run_id')
    gate = 'GEMINI_AUTOSUBMIT_ENABLED' if a.mode == 'production' else 'GEMINI_ISOLATED_LIVE_ENABLED'
    if os.environ.get(gate, '').lower() != 'true':
        raise SystemExit(f'{gate} 未明確啟用；不呼叫模型、不寫 GitHub')
    if a.now:
        fake = datetime.fromisoformat(a.now)
        fake = fake.replace(tzinfo=TW) if fake.tzinfo is None else fake.astimezone(TW)
        clock = lambda: fake
    else:
        clock = lambda: datetime.now(TW)
    now = clock()
    a.path = f'{now:%Y-%m-%d}/gemini.md' if a.mode == 'production' else f'test/gemini-autosubmit/{a.test_id}/{now:%Y-%m-%d}/gemini.md'
    repo, token = os.environ.get('REPOSITORY', ''), os.environ.get('GH_TOKEN', '')
    if repo != 'hsy19970911-cmyk/ai-trading-arena' or not token:
        raise SystemExit('缺合法 repository 或 GitHub token，不呼叫 Gemini')
    gh = GitHub(repo, token)
    frozen_body = None

    def readfile(p):
        if a.edition == 2 and p == a.path:
            return frozen_body
        return gh.get(p)[0]

    report = dict(edition=a.edition, mode=a.mode, now_tw=f'{now:%Y-%m-%d %H:%M:%S}', path=a.path)
    try:
        if not is_trading_day(now.date()):
            raise Refuse('非交易日不交卷')
        _write_time(now, a.edition, clock, a.mode == 'production', a.ignore_window)
        frozen_body, frozen_sha = frozen_first(gh, a.path, a.edition, now.date())
        text, meta = build(a, now, Gemini(), gh, readfile)
        report.update(meta)
        if a.dry_run or not gh:
            report['result'] = 'dry-run（未寫入）'; print(text)
        else:
            report.update(submit(gh, a.path, text, a.edition, now, expected_sha=frozen_sha,
                                 clock=clock, production=a.mode == 'production', ignore_window=a.ignore_window))
        code = 3 if report.get('result') == 'written_unverified' else 0
    except Refuse as e:
        report['result'] = 'refused'; report['reason'] = str(e); code = 2
    out = json.dumps(report, ensure_ascii=False, indent=1)
    print(out)
    if os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a', encoding='utf-8') as f:
            f.write(f'## Gemini 自動交卷 第{a.edition}版（{a.mode}）\n```json\n{out}\n```\n')
    return code


if __name__ == '__main__':
    sys.exit(main())
