# 練蠱比賽行情橋接（測試版，未上線）

獨立程式，只讀行情、只交作業，沒有下單功能。流程：Windows 電腦抓行情 → 凍結成一份有編號的快照 → 四家拿同一份 → 作業檢查後交到 GitHub → 回讀核對。
AI 不會連進電腦；唯讀介面只聽 `127.0.0.1:8010`，不需要開 Port 8000。行情只存本機，已列入 `.gitignore`。

| 商品 | 來源 | 需要改看盤程式嗎 |
|---|---|---|
| 大台 TX | 本機看盤程式的 `GET /data`、`/ta/data` | 不用 |
| 微台 TMF | 群益第 1 頁報價（`arena_tap.py`） | 要加掛勾 |
| 個股期 | 同上，代碼來自 `sf_list.json` | 要加掛勾 |
| 現股 | 富果免費方案 | 不用 |

微台必須是名稱含「微」的獨立商品，否則標 `unavailable`，不會用大台代替。

## 安裝（收盤後 13:50～14:50 做）
1. 把 `bridge` 資料夾放進看盤程式資料夾（`元件\x86\bridge\`），`config.example.json` 複製成 `config.json`，repo 的 `題目.md` 也放進來。
2. 設環境變數 `FUGLE_API_KEY`、`GEMINI_API_KEY`、`ARENA_GITHUB_TOKEN`（只限這個 repo、只開 Contents 讀寫）。不要寫進檔案。
3. 先不改看盤程式，執行 `python arena_bridge.py probe`：大台和現股應該通過。
4. 微台、個股期：把 `arena_tap.py` 複製到 `watch_tx.py` 旁邊，執行 `python bridge\apply_tap_patch.py watch_tx.py`（只產生 `.patched.py` 供檢查）；沒問題再加 `--apply`，然後重開看盤程式。還原用 `--undo`。
5. `python arena_bridge.py submit-test`：只寫 `test/arena-bridge/`。
6. 交易日 09:05～13:20 再跑一次 `probe`，全部是 `fresh` 才算通過。
7. `python arena_bridge.py run` 常駐。

手動的三家：提示詞在 `arena_data\日期\{ai}_v1_prompt.md`，把回覆存成 `arena_inbox\日期\{ai}_v1.md`（第二版是 `_v2.md`），程式會檢查、提交、回讀。

## 時間
08:00–08:30 第一版；09:21–09:30 第二版；13:50 結算草稿。休市、休市日查不到、或開盤後全部行情過期時都不交。

## 測試
`python -m unittest discover -s tests`
