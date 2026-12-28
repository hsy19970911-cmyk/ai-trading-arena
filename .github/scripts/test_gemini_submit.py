# -*- coding: utf-8 -*-
"""gemini_submit.py 離線測試（假 Gemini、假 GitHub、假行情；不連網、不寫 repo）。
執行：python -m pytest .github/scripts/test_gemini_submit.py -q"""
import os, sys, base64, hashlib
from datetime import date, datetime
import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gemini_submit as G

TW = G.TW
D = date(2026, 12, 28)


def plan(ver='第一版', day='2026-12-28', extra_orders='', head=''):
    return head + f"""版本: {ver}
日期: {day}
AI: Gemini
大盤看法: 盤整
信心: 2
昨收資料: 台指期 待確認；2603 昨收 200（富果 2026-12-24）
參考昨天: 無
台指期規則:
  - 條件: 09:05 後 5 分 K 收盤突破 08:45–09:05 高點
    動作: 做多
    停損: 進場價 − 40 點
    出場: 進場價 + 80 點或 13:25
    失效條件: 10:30 前未觸發取消
    理由: [區間突破]
  - 條件: 10:30 後 5 分 K 收盤跌破當日低點
    動作: 做空
    停損: 進場價 + 40 點
    出場: 進場價 − 80 點或 13:25
    失效條件: 12:00 前未觸發取消
    理由: [跌破低點]
個股期:
  - 代號: 2603
    規格: 一般
    方向: 做多
    進場條件: 09:15 後 5 分 K 收在 204 以上
    停損: 199
    T1: 210
    T2: 214
    失效條件: 11:00 前未觸發
    理由: [突破昨高]
{extra_orders}現股當沖:
"""


# ---------------- 交易日與時間窗 ----------------
def test_trading_days_and_prev():
    assert G.is_trading_day(D) and not G.is_trading_day(date(2026, 12, 25)) and not G.is_trading_day(date(2026, 12, 26))
    assert not G.is_trading_day(date(2026, 10, 23)) and not G.is_trading_day(date(2027, 2, 4))
    assert G.prev_trading_day(D) == date(2026, 12, 24)
    with pytest.raises(G.Refuse):
        G.is_trading_day(date(2028, 1, 3))


@pytest.mark.parametrize('ed,hm,ok', [(1, (7, 59), False), (1, (8, 0), True), (1, (8, 29), True), (1, (8, 30), False),
                                      (2, (9, 14), False), (2, (9, 15), True), (2, (9, 29), True), (2, (9, 30), False)])
def test_windows(ed, hm, ok):
    now = datetime(2026, 12, 28, *hm, tzinfo=TW)
    if ok:
        G.check_window(now, ed)
    else:
        with pytest.raises(G.Refuse):
            G.check_window(now, ed)


# ---------------- 格式與規則檢查 ----------------
def test_validate_ok():
    assert G.validate(plan(), D, 1, {'2603': 200}) == []


@pytest.mark.parametrize('mutate,word', [
    (lambda t: t.replace('日期: 2026-12-28', '日期: 2026-12-24'), '日期'),
    (lambda t: t.replace('版本: 第一版', '版本: 初版'), '版本'),
    (lambda t: t.replace('AI: Gemini', 'AI: Claude'), 'AI'),
    (lambda t: t.replace('代號: 2603', '代號: 2330'), '市值前 5'),
    (lambda t: t.replace('    T2: 214\n', ''), 'T2'),
    (lambda t: t.replace('停損: 199', '停損: 150'), '±15%'),
    (lambda t: t.replace('信心: 2', '信心: 9'), '信心'),
])
def test_validate_rejects(mutate, word):
    assert any(word in x for x in G.validate(mutate(plan()), D, 1, {'2603': 200, '2330': 1000}))


def test_validate_no_prev_close_and_caps():
    assert any('查不到昨收' in x for x in G.validate(plan(), D, 1, {}))
    many = ''.join(f"""  - 代號: 26{i:02d}
    規格: 小型
    方向: 做多
    進場條件: 09:15 後 5 分 K 收在 100 以上
    停損: 95
    T1: 105
    T2: 108
    失效條件: 11:00
    理由: [x]
""" for i in range(10, 14))
    pc = {'2603': 200, **{f'26{i:02d}': 100 for i in range(10, 14)}}
    assert any('超過 3 檔' in x for x in G.validate(plan(extra_orders=many), D, 1, pc))


def test_validate_v2_needs_change_log():
    t = plan('第二版')
    assert any('修改紀錄' in x for x in G.validate(t, D, 2, {'2603': 200}))
    assert G.validate('修改紀錄:\n2603 / 保留 / 未觸發\n' + t, D, 2, {'2603': 200}) == []


# ---------------- 第二版：已觸發保護 ----------------
def test_protect_v2_keeps_possibly_triggered_verbatim():
    v1 = plan()
    now = datetime(2026, 12, 28, 9, 20, tzinfo=TW)
    # Gemini 想改 2603 的停損、刪掉 09:05 的台指期規則、改 10:30 的規則
    v2 = '修改紀錄:\n- x\n' + plan('第二版').replace('停損: 199', '停損: 190').replace(
        '  - 條件: 09:05 後 5 分 K 收盤突破 08:45–09:05 高點\n    動作: 做多\n    停損: 進場價 − 40 點\n    出場: 進場價 + 80 點或 13:25\n    失效條件: 10:30 前未觸發取消\n    理由: [區間突破]\n', '').replace(
        '進場價 + 40 點', '進場價 + 30 點')
    out, keep = G.protect_v2(v1, v2, now)
    assert '停損: 199' in out and '停損: 190' not in out                       # 2603（09:15 條件，可能已觸發）原文保留
    assert '09:05 後 5 分 K 收盤突破' in out                                     # 被刪的可能已觸發規則補回
    assert '進場價 + 30 點' in out                                               # 10:30 的規則還沒觸發，可以改
    assert any('2603' in k for k in keep) and len(keep) == 2


def test_provably_untriggered():
    now = datetime(2026, 12, 28, 9, 20, tzinfo=TW)
    assert G.provably_untriggered({'進場條件': '10:00 後 5 分 K 收在 100 以上'}, now)
    assert not G.provably_untriggered({'進場條件': '突破 100'}, now)                # 沒時間 → 不能證明
    assert not G.provably_untriggered({'進場條件': '09:15 後 收在 100 以上'}, now)


# ---------------- 假 GitHub ----------------
class FakeGH:
    def __init__(self, files=None, tamper=False):
        self.files = dict(files or {}); self.commits = []; self.reads = []; self.tamper = tamper

    def get(self, path):
        self.reads.append(path)
        if path not in self.files:
            return None, None
        b = self.files[path]
        return b, hashlib.sha1(b.encode()).hexdigest()

    def put(self, path, body, message, sha=None):
        cur = self.get(path)[1]
        if sha != cur:
            raise G.Refuse('GitHub 寫入失敗 HTTP 409（不覆蓋）')
        self.files[path] = body + ('竄改' if self.tamper else '')
        c = hashlib.sha1((path + body + str(len(self.commits))).encode()).hexdigest()
        self.commits.append((c, message))
        return c, hashlib.sha1(body.encode()).hexdigest(), '2026-12-28T00:10:05Z'


def test_submit_v1_create_only_and_v2_cas():
    gh = FakeGH(); now = datetime(2026, 12, 28, 8, 10, tzinfo=TW)
    r = G.submit(gh, '2026-12-28/gemini.md', plan(), 1, now)
    assert r['committed_tw'] == '2026-12-28 08:10:05' and len(gh.commits) == 1
    with pytest.raises(G.Refuse):
        G.submit(gh, '2026-12-28/gemini.md', plan(), 1, now)                    # 第一版不覆蓋
    r2 = G.submit(gh, '2026-12-28/gemini.md', '修改紀錄:\n全部保留\n'+plan('第二版'), 2, datetime(2026,12,28,9,20,tzinfo=TW), expected_sha=gh.get('2026-12-28/gemini.md')[1])
    assert r2['commit'] != r['commit'] and len(gh.commits) == 2                  # 第一版留在歷史


def test_submit_readback_mismatch_refused():
    result = G.submit(FakeGH(tamper=True), 'p.md', plan(), 1, datetime(2026, 12, 28, 8, 10, tzinfo=TW))
    assert result['result'] == 'written_unverified' and result['commit']


# ---------------- 端到端（假 Gemini、假行情） ----------------
class Args:
    def __init__(self, edition, path='2026-12-28/gemini.md'):
        self.edition, self.mode, self.ignore_window, self.path = edition, 'production', False, path


@pytest.fixture
def offline(monkeypatch):
    monkeypatch.setattr(G, 'taifex_daily', lambda today, prev: ('台指期日盤收盤：待確認（測試）', None))
    monkeypatch.setattr(G, 'stock_info', lambda code, today, ed: {'code': code, 'name': 'x', 'prev_close': 200, 'quote_date': '2026-12-24'} if code == '2603' else None)


def reader(gh):
    return lambda p: gh.get(p)[0]


def test_build_v1_ok_and_reads_only_allowed(offline):
    gh = FakeGH({'題目.md': '題目', '2026-12-28/gpt.md': '別人的作業', '2026-12-24/成績與檢討.md': '昨天檢討'})
    answers = iter(['2603\n2330', plan()])
    gem = G.Gemini(caller=lambda p: next(answers))
    text, meta = G.build(Args(1), datetime(2026, 12, 28, 8, 10, tzinfo=TW), gem, gh, reader(gh))
    assert meta['codes'] == ['2603'] and gem.calls == 2
    assert set(gh.reads) <= {'題目.md', '2026-12-24/成績與檢討.md'}                 # 沒讀其他選手當天作業


def test_build_invalid_twice_refused(offline):
    gh = FakeGH({'題目.md': '題目'})
    gem = G.Gemini(caller=lambda p: 'NONE' if '先不要寫計畫' in p else plan(day='2026-12-24'))
    with pytest.raises(G.Refuse) as e:
        G.build(Args(1), datetime(2026, 12, 28, 8, 10, tzinfo=TW), gem, gh, reader(gh))
    assert '手動備援' in str(e.value) and gem.calls == 3


def test_build_refuses_non_trading_day_and_window(offline):
    gh = FakeGH({'題目.md': '題目'}); gem = G.Gemini(caller=lambda p: plan())
    with pytest.raises(G.Refuse, match='不是交易日'):
        G.build(Args(1), datetime(2026, 12, 25, 8, 10, tzinfo=TW), gem, gh, reader(gh))
    with pytest.raises(G.Refuse, match='不事後補交'):
        G.build(Args(1), datetime(2026, 12, 28, 8, 45, tzinfo=TW), gem, gh, reader(gh))
    assert gem.calls == 0


def test_build_v2_reads_own_v1_and_protects(offline):
    gh = FakeGH({'題目.md': '題目', '2026-12-28/gemini.md': plan()})
    v2 = '修改紀錄:\n- 2603 / 修改 / x\n' + plan('第二版').replace('停損: 199', '停損: 190')
    clean = '修改紀錄:\n- 全部交易區段 / 保留 / 保守\n' + plan('第二版')
    answers = iter(['2603', v2, clean])
    gem = G.Gemini(caller=lambda p: next(answers))
    text, meta = G.build(Args(2), datetime(2026, 12, 28, 9, 20, tzinfo=TW), gem, gh, reader(gh))
    assert '停損: 199' in text and meta['kept_from_v1'] == ['全部交易區段原文保留'] and gem.calls == 3
    assert set(gh.reads) <= {'題目.md', '2026-12-24/成績與檢討.md', '2026-12-28/gemini.md'}


def test_gemini_quota_error_refused(monkeypatch):
    def boom(*a, **k):
        raise G.HTTPError('u', 429, 'quota', {}, None)
    monkeypatch.setattr(G, 'http_json', boom)
    with pytest.raises(G.Refuse, match='額度'):
        G.Gemini(key='k').ask('x')


def test_max_calls():
    gem = G.Gemini(caller=lambda p: 'x')
    for _ in range(G.MAX_CALLS):
        gem.ask('a')
    with pytest.raises(G.Refuse):
        gem.ask('a')


def test_production_cannot_fake_time():
    with pytest.raises(SystemExit):
        G.main(['--edition', '1', '--mode', 'production', '--now', '2026-12-28T08:10'])
