#!/usr/bin/env python3
"""每日繳交檢查（固定腳本，不改任何參賽者的檔案）。

只讀 git 紀錄，產生 YYYY-MM-DD/繳交狀態.md。
用法：python3 .github/scripts/submission_check.py [YYYY-MM-DD]
"""
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

TW = timezone(timedelta(hours=8))
CONTESTANTS = [("Claude", "claude.md"), ("GPT", "gpt.md"), ("Gemini", "gemini.md"), ("Muse", "muse.md")]
V1_DEADLINE = (8, 30)
V2_OPEN = (9, 15)
V2_DEADLINE = (9, 30)
STATUS_NAME = "繳交狀態.md"


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def commits_for(path):
    """該檔案所有 commit，由舊到新：(sha, 時間, 作者)。"""
    out = git("log", "--reverse", "--format=%H%x09%cI%x09%an", "--", path)
    rows = []
    for line in out.splitlines():
        sha, when, author = line.split("\t", 2)
        rows.append((sha, datetime.fromisoformat(when).astimezone(TW), author))
    return rows


def content_at(sha, path):
    try:
        return git("show", f"{sha}:{path}")
    except subprocess.CalledProcessError:
        return None  # 該 commit 刪除了檔案


def field(text, name):
    m = re.search(rf"^\s*{name}\s*[:：]\s*(.*)$", text or "", re.M)
    return m.group(1).strip() if m else None


def version_of(text):
    """1、2，或 None（沒寫、看不懂、兩個都寫）。規則和 bridge/arena_bridge.py 的 version_of 相同，測試會比對。"""
    v = field(text, "版本") or ""
    m = re.match(r'(?:第|[vV])?\s*([一二12１２])\s*(?:版|$|(?=[\s(（]))(.*)$', v)
    if not m:
        return None
    num = lambda c: '一二三四五'.find(c) + 1 or int(c)
    main, rest = num(m[1]), m[2]
    for x in re.finditer(r'第\s*([一二三四五\d])\s*版|(?<![A-Za-z])[vV]\s*(\d)(?!\d)|(?<![\d第])([一二三四五\d])\s*版|(?<!\d)[/／、,，&＆+＋~～及和與跟或至到-]\s*([一二12１２])(?=\s*(?:$|[)）/／、，]))', rest):
        other = num(next(g for g in x.groups() if g))
        if other == main:
            continue
        # 提到另一版：只有第二版說明自己是在修正第一版，才不算模糊；其他版次（第三版等）一律拒絕
        before = re.search(r'(修正|修改|更新|取代|調整|沿用|延續|參考|依據|根據|原)了?\s*$', rest[:x.start()])
        after = re.match(r'\s*的?\s*(作廢|取消|失效|修正|修改|更新|調整)', rest[x.end():])
        if (main, other) != (2, 1) or not (before or after) or not re.search('第|版', x[0]):
            return None
    return main


def date_ok(text, day):
    """None = 沒寫日期，True/False = 有寫日期、是否為今天。"""
    v = field(text, "日期")
    if not v:
        return None
    found = re.findall(r"(\d{4})\s*[-/年.]\s*(\d{1,2})\s*[-/月.]\s*(\d{1,2})", v)
    if not found:
        return None
    return any((int(y), int(m), int(d)) == (day.year, day.month, day.day) for y, m, d in found)


def is_bot(author):
    return author.endswith("[bot]") or author.lower() in {"github-actions", "dependabot"}


def lateness(when, deadline):
    mins = int((when - deadline).total_seconds() // 60)
    return "準時" if when <= deadline else f"遲交 {mins} 分"


def hhmm(t):
    return t.strftime("%H:%M")


def check(day_str, now):
    day = datetime.strptime(day_str, "%Y-%m-%d").replace(tzinfo=TW)
    d1 = day.replace(hour=V1_DEADLINE[0], minute=V1_DEADLINE[1])
    d2_open = day.replace(hour=V2_OPEN[0], minute=V2_OPEN[1])
    d2 = day.replace(hour=V2_DEADLINE[0], minute=V2_DEADLINE[1])
    folder_exists = os.path.isdir(day_str)
    rows, notes = [], []

    for name, fname in CONTESTANTS:
        path = f"{day_str}/{fname}"
        commits = [c for c in commits_for(path)] if os.path.exists(path) else []
        # 第二版另存新檔（claude_v2.md）；舊做法寫在同一個檔案的也照算
        path2 = path[:-3] + "_v2.md"
        extra = commits_for(path2) if os.path.exists(path2) else []
        issues = []
        if not commits and not extra:
            v1 = "缺交" if now >= d1 else "未到截止"
            v2 = "缺交" if now >= d2 else "未到截止"
            if now >= d1:
                issues.append("缺交")
            rows.append((name, "沒有", v1, v2, "-", "、".join(issues) or "-"))
            continue

        last_sha, last_t, last_author = max(commits + extra, key=lambda c: c[1])

        # 第一版：第一次存進 repo 的時間
        if commits:
            first_t = commits[0][1]
            v1 = f"{hhmm(first_t)} {lateness(first_t, d1)}"
            if first_t > d1:
                issues.append("第一版遲交")
        else:
            v1 = "缺交" if now >= d1 else "未到截止"
            if now >= d1:
                issues.append("只有第二版，第一版缺交")

        # 第二版：第一次之後、內容標「版本: 第二版」的最後一次 commit
        v2_commits = [c for c in commits[1:] if version_of(content_at(c[0], path)) == 2]
        if commits and version_of(content_at(commits[0][0], path)) == 2 and not v2_commits:
            v2_commits = [commits[0]]
        v2_commits += [c for c in extra if version_of(content_at(c[0], path2)) == 2]
        v2_commits.sort(key=lambda c: c[1])
        on_time_v2 = [c for c in v2_commits if c[1] <= d2]
        if on_time_v2:
            t = on_time_v2[-1][1]
            v2 = f"{hhmm(t)} 準時"
            if t < d2_open:
                v2 = f"{hhmm(t)} 太早"
                issues.append("第二版早於 09:15")
        elif v2_commits:
            t = v2_commits[0][1]
            v2 = f"{hhmm(t)} {lateness(t, d2)}"
            issues.append("第二版遲交")
        elif now < d2:
            v2 = "未到截止"
        else:
            v2 = "沒交（照第一版）"
            if any(commits[0][1] < c[1] <= d2 for c in commits[1:]):
                issues.append("有修改但沒標第二版")

        late_edits = [c for c in commits + extra if c[1] > d2]
        if late_edits:
            issues.append(f"09:30 後又改 {len(late_edits)} 次")

        for label, fp, cs in (("", path, commits), ("第二版檔案", path2, extra)):
            if not cs:
                continue
            latest = content_at(cs[-1][0], fp)
            if version_of(latest) is None:
                issues.append(f"{label}沒標版本")
            elif label and version_of(latest) != 2:
                issues.append("第二版檔案標成第一版")
            dk = date_ok(latest, day)
            if dk is False:
                issues.append(f"{label}日期不是今天")
            elif dk is None:
                issues.append(f"{label}日期沒寫或看不懂")

            # 覆蓋保護：自動流程改了不是它建立的檔案
            for sha, t, author in cs[1:]:
                if is_bot(author) and not is_bot(cs[0][2]):
                    issues.append(f"{label}{hhmm(t)} 被自動流程 {author} 覆蓋（{sha[:7]}）")
            # 第二版檔案只能新建一次
            if label and len(cs) > 1:
                issues.append(f"第二版檔案建立後又被改 {len(cs) - 1} 次（{'、'.join(c[2] for c in cs[1:])}）")

        rows.append((name, "有", v1, v2, f"{hhmm(last_t)} {last_author}", "、".join(issues) or "-"))

    lines = [
        f"# {day_str} 繳交狀態",
        "",
        f"檢查時間：{now.strftime('%Y-%m-%d %H:%M')}（台灣時間），由 `.github/workflows/submission-check.yml` 自動產生，每次檢查整份重寫，舊結果看 git 紀錄。",
        "",
        "時間一律用 commit 時間（台灣時間）。第一版截止 08:30，第二版 09:15 到 09:30。",
        "這份只記錄繳交狀況，不改任何參賽者的檔案，也不影響其他參賽者。是否計分照 題目.md。",
        "",
    ]
    if not folder_exists and now >= d1:
        lines += ["**今天沒有任何參賽檔案。** 可能是休市日，或四家都沒交。", ""]
    lines += [
        "| 參賽者 | 檔案 | 第一版 | 第二版 | 最後修改 | 異常 |",
        "|---|---|---|---|---|---|",
    ]
    lines += [f"| {' | '.join(r)} |" for r in rows]
    lines += [""] + notes
    return "\n".join(lines).rstrip() + "\n"


def main():
    now = datetime.now(TW)
    day_str = sys.argv[1] if len(sys.argv) > 1 and sys.argv[1].strip() else now.strftime("%Y-%m-%d")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day_str):
        raise SystemExit("日期格式要是 YYYY-MM-DD")
    report = check(day_str, now)
    os.makedirs(day_str, exist_ok=True)
    out = os.path.join(day_str, STATUS_NAME)
    with open(out, "w", encoding="utf-8") as f:
        f.write(report)
    print(report)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write(f"status_file={out}\n")


if __name__ == "__main__":
    main()
