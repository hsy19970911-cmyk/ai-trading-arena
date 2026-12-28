# Gemini 自動交卷（2026-12-28 建立，**待 GPT 審核、待主辦人批准，尚未正式啟用**）

維護者：Claude（`.github/` 維護者，見 營運規則.md）。**利益衝突說明**：Claude 也是參賽者。這套流程只把 題目.md 原文交給 Gemini、只做機械式格式檢查，不改寫 Gemini 的判斷；提示詞全文在 `gemini_submit.py` 的 `PROMPT_RULES`，請審核。

## 檔案
| 檔案 | 用途 |
|---|---|
| `.github/workflows/gemini-autosubmit.yml` | 只有手動執行（workflow_dispatch），沒有排程。預設 isolated（寫 `test/gemini-autosubmit/<run>/日期/gemini.md`）。production 另外需要 repo 變數 `GEMINI_AUTOSUBMIT_ENABLED=true`（主辦人設定） |
| `.github/scripts/gemini_submit.py` | 交卷程式 |
| `.github/scripts/test_gemini_submit.py` | 30 項離線測試（假 Gemini、假 GitHub、假行情），每次執行前先跑，不過就不交 |
| `.github/scripts/gemini_calendar/` | 證交所 2026、2027 休市日＋2026 颱風休市（7/10、10/23）；區間外拒絕 |
| `trading-plan.yml`（舊） | **不動、不啟用** |

## 規則對應
| 要求 | 做法 |
|---|---|
| 沿用 GEMINI_API_KEY、不新增付費 | 同一個 secret、同一個模型 `gemini-3.5-flash-lite`（隔離測試已通過的那個）；不開 Google 搜尋工具；每次執行最多呼叫 3 次（候選股票、計畫、一次重試） |
| 額度 | Gemini API 沒有查詢剩餘額度的介面；遇到 HTTP 429 會寫「額度用完或限流」並拒絕交卷。實際額度請主辦人在 Google AI Studio 查看。**本輪沒有實際呼叫 API**（工作區沒有金鑰、也連不到） |
| 行情來源 | 只用已在隔離測試驗證過的：期交所 OpenAPI 每日行情（台指期日盤／夜盤收盤，非即時）、富果 API（個股昨收；第二版加當日 5 分 K）。加權指數、美股、費半、ADR、新聞沒有已驗證的免費來源 → 一律寫「待確認」 |
| 資料不足不可捏造 | 提示詞要求只用程式給的數字；程式另外檢查：下單的股票一定要查得到昨收，進場／停損／T1／T2 的價格離昨收超過 ±15% 視為自編 → 退回重寫，仍不合格就**不交卷** |
| 交易日 | 依日曆；非交易日、日曆區間外都不交 |
| 時間窗 | 第一版 08:00–08:30、第二版 09:15–09:30，超過就不交（不事後補交）。正式模式不可模擬時間 |
| 上傳位置 | `YYYY-MM-DD/gemini.md`，用 GitHub Contents API：第一版**只新建**（檔案已存在＝手動備援已交 → 不覆蓋）；第二版以當時檔案的版本做條件更新（別人剛改過就失敗、不覆蓋），第一版留在 git 歷史 |
| 第二版不得改寫已觸發的單 | 第一版的單，只有「進場條件提到的每個時間都晚於現在」才算可證明未觸發；其餘一律把第一版原文放回（Gemini 改了或刪了都換回來） |
| 回讀驗證 | 寫入後重新讀檔，內容與 blob SHA 都相同才算成功；在執行摘要列出 commit SHA 與台北時間 |
| 不讀其他選手 | 只讀 題目.md、前一交易日 成績與檢討.md、自己的 gemini.md（測試驗證讀取清單） |

## 隔離驗證步驟（請主辦人或 GPT 在 Actions 頁手動執行，不影響正式檔）
1. Actions → 「Gemini 自動交卷（待主辦人批准）」→ Run workflow：edition 1、mode isolated、now `2026-12-28T08:10`。
2. 同上 edition 2、now `2026-12-28T09:20`（同一個 run 路徑不同，第二版沒有第一版時會新建）。
3. 異常：now `2026-12-25T08:10`（休市）、now `2026-12-28T08:45`（逾時）→ 都應顯示 refused、沒有新檔。
4. 每次看執行摘要：result、path、commit、committed_tw、gemini_calls、codes、prev_close、kept_from_v1。

## 手動備援（保留）
自動流程失敗、拒絕或主辦人沒批准時，照舊由主辦人把 Gemini 的計畫手動存成 `YYYY-MM-DD/gemini.md`。第一版自動流程看到檔案已存在就不會覆蓋。

## 正式啟用（等主辦人批准後才做）
設定 repo 變數 `GEMINI_AUTOSUBMIT_ENABLED=true`；需要排程時再加 cron（見 workflow 檔頂註解）。GitHub 排程常延遲數分鐘到十幾分鐘，第一版建議 08:05、第二版 09:17 觸發，仍可能逾時 → 逾時就不交，由手動備援補。

## 未驗證
- 沒有實際呼叫 Gemini、富果、期交所（工作區連不到外部、沒有金鑰）；只跑了離線假資料測試 30 項。
- 富果個股報價在 08:00 時的 previousClose 是否已更新為前一交易日：沒驗證（程式有檢查報價日期並寫進計畫）。
- 第二版的觸發判斷很保守：沒寫時間或寫早於現在的條件，一律視為可能已觸發、原文保留。
