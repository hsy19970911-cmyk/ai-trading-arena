"""One-off owner-authorized 2026-12-29 Gemini pilot. Only branch push markers trigger.
No brokerage/order APIs, no Fugle calls (free quota not separately confirmed).
"""
import datetime as dt
import hashlib
import json
import math
import os
import sys
from pathlib import Path
import gemini_submit as G

DATE = dt.date(2026, 12, 29)
BRANCH = 'refs/heads/dot/gemini-autosubmit-fix-20261229'
REPO = 'hsy19970911-cmyk/ai-trading-arena'
MARKERS = {f'docs/management/gemini-pilot-trigger/20261229-v{ed}.txt': ed for ed in (1, 2)}
SCRIPT_SHA = 'b5b71abebd2d45abf4b1f09a3c9ece65efe07b57f0d78b6a175c3ad3ef4b537c'
verified_daily = False

def select_edition(event, now):
    if not now.tzinfo or now.astimezone(G.TW).date() != DATE:
        raise G.Refuse('not the single approved Taiwan pilot date')
    if event.get('ref') != BRANCH:
        raise G.Refuse('not approved branch')
    head = event.get('head_commit') or {}
    added, modified, removed = head.get('added'), head.get('modified'), head.get('removed')
    if not isinstance(added, list) or len(added) != 1 or modified != [] or removed != [] or added[0] not in MARKERS:
        raise G.Refuse('only one exactly allowed NEW trigger file is accepted')
    edition = MARKERS[added[0]]
    G.check_window(now.astimezone(G.TW), edition)
    return edition, added[0]

def daily_micro(today, prev):
    global verified_daily
    verified_daily = False
    try:
        _, rows = G.http_json('https://openapi.taifex.com.tw/v1/DailyMarketReportFut', timeout=15)
        out = []
        for row in rows if isinstance(rows, list) else []:
            if row.get('Contract') != 'TMF' or str(row.get('ContractMonth(Week)', '')).strip() != '202701':
                continue
            d = dt.datetime.strptime(str(row['Date']).replace('/', '').replace('-', ''), '%Y%m%d').date()
            session = str(row.get('TradingSession', '')).strip()
            px = float(str(row['Last']).replace(',', ''))
            if not math.isfinite(px) or px <= 0:
                continue
            if d == prev and ('一般' in session or session.lower() == 'regular'):
                out.append((str(d), '日盤', px))
            if d == today and ('盤後' in session or session.lower() == 'after hours'):
                out.append((str(d), '盤後', px))
        # Reject inconsistent duplicates for a session rather than guess.
        unique = sorted(set(out))
        if unique and len({(a,b) for a,b,_ in unique}) == len(unique):
            verified_daily = True
            return '；'.join(f'微台 TMF 202701 {d} {ses}最後成交 {px:g}' for d,ses,px in unique) + '（期交所官方 OpenAPI 日報；非即時，不是大台）', unique
    except (OSError, ValueError, TypeError, KeyError, AttributeError, G.HTTPError, G.URLError):
        pass
    return '微台 TMF 202701 合法日期日報：待確認（尚無確證，不以大台/現股代替）', None

def main():
    if os.environ.get('GITHUB_REPOSITORY') != REPO or os.environ.get('REPOSITORY') != REPO or os.environ.get('GITHUB_EVENT_NAME') != 'push' or os.environ.get('GITHUB_RUN_ATTEMPT') != '1':
        raise G.Refuse('only actual first-attempt approved push can invoke this pilot')
    if hashlib.sha256(Path(G.__file__).read_bytes()).hexdigest() != SCRIPT_SHA:
        raise G.Refuse('runner fingerprint mismatch')
    with open(os.environ['GITHUB_EVENT_PATH'], encoding='utf-8') as f:
        event = json.load(f)
    edition, marker = select_edition(event, dt.datetime.now(G.TW))
    if Path(marker).read_text(encoding='utf-8') != f'Gemini pilot 2026-12-29 edition {edition}\n':
        raise G.Refuse('trigger text mismatch')
    if not os.environ.get('GEMINI_API_KEY','').strip():
        raise G.Refuse('existing Gemini secret missing; no call')
    G.taifex_daily = daily_micro
    G.stock_info = lambda code, today, edition: None
    G.PROMPT_RULES += ('\n本日正式試行只使用可核實的期交所微台近月日報，非即時。未確認股期/現股報價與免費授權，所以個股期、現股當沖保持空段。'
                       '如果微台資料待確認，不得寫任何可執行微台交易單，交易區段保持空白；若有日前已核可日報，只能作為參考，不能冒稱即時。'
                       '交易若涉及日內確認或保證金、帳戶風控、分K或成交價，必須待實際證據確認；不要編造。'
                       '第二版沒有合法即時分K驗證時，原第一版全部交易區段逐字保留，修改紀錄說明，不更改交易判斷，不新增。'
                       '輸出仍由 Gemini 自己決定，沒有足夠資料時合法選擇不交易。')
    original_build = G.build
    def checked_build(*args, **kwargs):
        body, meta = original_build(*args, **kwargs)
        parsed = G.sections(body)
        if parsed['個股期'] or parsed['現股當沖']:
            raise G.Refuse('pilot cannot trade unsupported stock quotes')
        if not verified_daily and parsed['台指期規則']:
            raise G.Refuse('no verified TMF reference; cannot submit executable orders')
        return body, meta
    G.build = checked_build
    return G.main(['--edition',str(edition),'--mode','production'])

if __name__ == '__main__':
    try:
        sys.exit(main())
    except G.Refuse as exc:
        print('REFUSED:', exc)
        sys.exit(2)
