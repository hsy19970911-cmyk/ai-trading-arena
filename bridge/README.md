# 練蠱比賽行情橋接（測試版，未上線）

獨立程式，只讀行情、只交作業，沒有下單功能。流程：Windows 電腦抓行情 → 凍結成一份有編號的快照 → 四家拿同一份 → 作業檢查後交到 GitHub → 回讀核對。
AI 不會連進電腦；唯讀介面只聽 `127.0.0.1:8010`，不需要開 Port 8000。行情只存本機，已列入 `.gitignore`。

| 商品 | 來源 | 需要改看盤程式嗎 |
|---|---|---|
| 大台 TX | 本機看盤程式的 `GET /data`、`/ta/data` | 不用 |
| 微台 TMF | 群益第 1 頁報價（`arena_tap.py`） | 要加掛勾 |
| 個股期 | 同上，代碼來自 `sf_list.json` | 要加掛勾 |
| 現股 | 富果免費方案 | 不用 |

微台、個股期只認白名單（`arena_feed\whitelist.json`）裡主辦人核准的代碼，其他一律 `unavailable`，不會用大台、小台或別的月份代替。

## 停用
`python arena_bridge.py disable`（或在 `arena_feed` 放一個叫 `DISABLED` 的檔案）：約 2 秒內停止記錄，下一輪訂閱（約 10 秒）退掉旁路商品，也停止交卷和結算。恢復用 `enable`。看盤程式不用重開。

## 安裝（收盤後 13:50～14:50 做）
1. 把 `bridge` 資料夾放進看盤程式資料夾（`元件\x86\bridge\`），`config.example.json` 複製成 `config.json`，repo 的 `題目.md` 也放進來。
2. 設環境變數 `FUGLE_API_KEY`、`GEMINI_API_KEY`、`ARENA_GITHUB_TOKEN`（只限這個 repo、只開 Contents 讀寫）。不要寫進檔案。
3. 先不改看盤程式，執行 `python arena_bridge.py probe`：大台和現股應該通過。
4. 微台、個股期：把 `arena_tap.py` 複製到 `watch_tx.py` 旁邊，執行 `python bridge\apply_tap_patch.py watch_tx.py`（只產生 `.patched.py` 供檢查）；沒問題再加 `--apply`，然後重開看盤程式。還原用 `--undo`。
5. `python arena_bridge.py submit-test`：只寫 `test/arena-bridge/`。
6. 確認代碼（微台、個股期各做一次，**每月換約後要重做**）：
   1. 收盤後 13:50～14:50：`python arena_bridge.py trial-code 代碼`。只有日盤和夜盤都沒有交易時才會試訂。
   2. 當天期交所日報公布後：`python arena_bridge.py verify-code 代碼`。開高低收要和官方日報剛好一個商品、一個月份完全相同才會寫進白名單。
   3. 主辦人看過名稱、商品、月份後：`python arena_bridge.py approve-code 代碼`。
7. 交易日 09:05～13:20 再跑一次 `probe`，全部是 `fresh` 才算通過。
8. `python arena_bridge.py run` 常駐。

手動的三家：提示詞在 `arena_data\日期\{ai}_v1_prompt.md`，把回覆存成 `arena_inbox\日期\{ai}_v1.md`（第二版是 `_v2.md`），程式會檢查、提交、回讀。

## 行情狀態
只有 `fresh` 可以當即時行情（`usable: true`）。

| 狀態 | 意思 |
|---|---|
| `fresh` | 即時，而且當盤資料完整（大台只看最近 60 根） |
| `no_recent_trade` | 連線正常，只是一陣子沒成交 |
| `outage` | 行情中斷 |
| `missing` | 當盤有分鐘缺資料 |
| `stale` | 過期，或沒有時間標記 |
| `closed`／`unavailable` | 非交易時段／沒有資料 |

五分鐘都走完、而且每分鐘資料都完整，才會有那一根 5 分 K。

## 時間
08:00–08:30 第一版；09:21–09:30 第二版（截止前 15 秒停止送出）；13:50 結算草稿。休市、休市日查不到、開盤後大台不是 `fresh` 都不交。

## 交卷規則
只能新建檔案，沒有覆蓋功能。第一版是 `日期/選手.md`，第二版另存 `日期/選手_v2.md`。結算時兩個檔案都會讀。

上線前要先套用 `v2_file.patch`（改 `題目.md`、`營運規則.md`、繳交檢查腳本），否則繳交檢查會把第二版記成沒交。套用：在 repo 根目錄執行 `git apply bridge/v2_file.patch`。

## 結算
每一分鐘都確認有資料、沒有看不懂的單、保證金已填，才會標成可確認的草稿；否則寫「不能結算」和原因，不給帳戶損益。

## 測試
`python -m unittest discover -s tests`
