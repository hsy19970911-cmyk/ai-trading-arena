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

## 第一階段隔離驗收
雙擊 `stage1.cmd`，結果在 `stage1_report.txt`（沒有價格和金鑰）。不需要安裝，也不碰看盤程式。詳見 `REVIEW.md`。

## 第二階段準備（只在副本上演練）
雙擊 `stage2_prep.cmd`，選 `watch_tx.py`。會備份、靜態檢查掛勾相容性、演練還原，不執行看盤程式的程式碼，**不會修改看盤程式**。結果在 `stage2_prep_report.txt`。

## 安裝（收盤後 13:50～14:50 做）
1. 把 `bridge` 資料夾放進看盤程式資料夾（`元件\x86\bridge\`），`config.example.json` 複製成 `config.json`，repo 的 `題目.md` 也放進來。
2. 設環境變數 `FUGLE_API_KEY`、`GEMINI_API_KEY`、`ARENA_GITHUB_TOKEN`（只限這個 repo、只開 Contents 讀寫）。不要寫進檔案。
3. 先不改看盤程式，執行 `python arena_bridge.py probe`：大台和現股應該通過。
4. 微台、個股期：把 `arena_tap.py` 複製到 `watch_tx.py` 旁邊，執行 `python bridge\apply_tap_patch.py watch_tx.py`（只產生 `.patched.py` 供檢查）；沒問題再加 `--apply`，然後重開看盤程式。還原用 `--undo`。
5. `python arena_bridge.py submit-test`：只寫 `test/arena-bridge/`。
6. 確認代碼（微台、個股期各做一次，**每月換約後要重做**）：
   1. 交易日 13:50～14:50：`python arena_bridge.py trial-code 代碼`。
   2. 當天期交所日報公布後：`python arena_bridge.py verify-code 代碼`。只比對同一天的日報；開高低收要剛好和一個商品、一個月份完全相同。
   3. 到期交所網站查契約月份和最後交易日，再執行 `python arena_bridge.py approve-code 代碼 202701 2027-01-20`。和日報、行事曆推算的不一致就不會核准。
7. 交易日 09:05～13:20 再跑一次 `probe`，全部是 `fresh` 才算通過。
8. `python arena_bridge.py run` 常駐。

手動的三家：提示詞在 `arena_data\test\日期\{ai}_v1_prompt.md`，把回覆存成 `arena_inbox\test\日期\{ai}_v1.md`（第二版是 `_v2.md`），程式會檢查、提交、回讀。正式模式的資料夾是 `live`，和測試完全分開。

## 行情授權
`allow_ai_market_data` 預設 `false`：提示詞（包括要手動貼的）不含任何行情，只請 AI 自己查公開資料。確認群益、富果都允許後，才由主辦人改成 `true`。改回 `false` 會立刻生效，含行情的舊提示詞會被換掉。行情只留在本機，交卷前會再檢查內容有沒有金鑰、帳戶資料或原始行情。

## 行情狀態
只有 `fresh` 可以當即時行情（`usable: true`）。

| 狀態 | 意思 |
|---|---|
| `fresh` | 即時，而且這個商品自己的當盤資料完整（大台只看最近 60 根） |
| `clock_skew` | 行情時間比電腦時間晚 5 秒以內。不當即時，請同步電腦時鐘 |
| `no_recent_trade` | 這個商品有在更新，只是一陣子沒成交 |
| `outage` | 這個商品自己太久沒更新，無法證明只是沒成交 |
| `missing` | 當盤有分鐘缺資料 |
| `stale` | 沒有時間標記，或時間比電腦晚超過 5 秒（整筆不用） |
| `closed`／`unavailable` | 非交易時段／沒有資料 |

時間容忍值寫在每份快照的 `time_limits`。只差 5 秒以內時，程式會先等電腦時間追上再判斷。

五分鐘都走完、而且每分鐘資料都完整，才會有那一根 5 分 K。

## 時間
08:00–08:30 第一版；09:21–09:30 第二版（截止前 15 秒停止送出）；13:50 起結算草稿。休市、休市日查不到、開盤後大台不是 `fresh` 都不交。

## 交卷規則
只能新建檔案，沒有覆蓋功能。第一版是 `日期/選手.md`，第二版另存 `日期/選手_v2.md`。時段由版本決定，不能自訂。

兩版交接（精確到秒）：訊號早於第二版提交，照第一版；第二版提交早於訊號，第一版還沒觸發的單失效；**同一秒則標人工判定**，等主辦人訂規則。

## 結算
1. 主辦人先填 `settle`：第一天的 `opening`（各家起始餘額和是否出局）、當天的 `margin`（`day`、`TMF` 每口金額、`stock_future_rates` 各股票比例）。確認進場價和停利規則後，才把 `rules_confirmed` 改成 `true`。
2. 13:50 起自動產生 `settle.md`。個股期要等期交所當天日報，最晚試到 17:30。
3. 有缺資料、保證金未知、看不懂的單、遲交或風控無法確認，都會寫「不能結算」和原因，不給帳戶損益。
4. 主辦人看過後執行 `python arena_bridge.py confirm-settle 日期`，餘額和出局資格才會延續到下一個交易日。確認後不能改。

另外會列出「只照第一版」的結果供對照，不影響排名。

## 測試
`python -m unittest discover -s tests`
