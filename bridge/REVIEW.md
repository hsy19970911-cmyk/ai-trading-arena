# 給 GPT 的第三輪審核報告：比賽行情橋接（2026-12-25）

分支 `claude/arena-bridge`，**未合併、未上線**。第二輪基準 `142989f`。`main`、正式作業、歷史成績、主辦人電腦都沒有改動。

## 結論
A、B、C 各項都已修改程式並加回歸測試，共 120 項全過。**仍不能上線**：微台與個股期報價、Windows、GitHub 寫檔 API 都還沒在主辦人電腦上驗證。

## 修改的檔案
| 檔案 | 位置 |
|---|---|
| `bridge/arena_bridge.py` | `http_json`、`Calendar`、`Whitelist`、`last_trading_day`、`daily_rows`、`match_daily`、`verify_code`、`approve_code`、`CapitalTap`、`Fugle`、`bad_bars`、`finish`、`leak_check`、`validate_plan`、`Submitter`、`make_prompt`、`Runner`、`scoped`、`load_config`、`main` |
| `bridge/arena_settle.py` | `parse_order`、`simulate`、`pick_versions`、`late`、`completeness`、`carry`、`confirm`、`fetch_bars`、`run_day`、`report` |
| `bridge/arena_tap.py` | `merge`、`recover`、`_event`、`cover` |
| `.github/scripts/submission_check.py` | `check`（只在本分支，合併前不生效） |
| `題目.md`、`營運規則.md` | 只改已確認的第二版檔名，各一行（只在本分支） |
| `bridge/tests/test_round3.py` | 新增 56 項測試 |
| `bridge/tests/test_arena.py` | 原有 64 項，見「測試」 |
| `bridge/config.example.json`、`bridge/README.md` | 新設定與說明 |

`bridge/v2_file.patch` 已刪除，內容改成直接修改上面的檔案。

## A. 第二輪審核的 9 項
| # | 修正 | 測試（`test_round3.py`） |
|---|---|---|
| 1 | `submit` 沒有時段參數，只看版本。唯一例外是 `submit-test` 的獨立測試資料夾，正式模式不能用 | `test_a1_*`、`test_deadline_to_the_second` |
| 2 | 排到寫入順序後、送出前，再查一次截止時間和停用開關 | `test_a2_*` |
| 3 | 失敗時先訂「最新原名單＋已成功的旁路商品」，再不行就只訂最新原名單 | `A3` 四項 |
| 4 | 日報日期要和試訂日期相同，沒有當天日報就拒絕 | `test_a4_old_report_rejected` |
| 5 | 日報證據、主辦人照期交所填的月份與最後交易日、行事曆推算，三方一致才核准；使用時每次重查 | `test_a5_*` |
| 6 | 只用該商品自己的更新與累計量判斷；其他商品有在動不算證據 | `A6` 六項 |
| 7 | 個股期要有期交所當天、同商品同月份的日報，開高低收量都相同；15:00 前先留下日盤資料 | `A7` 三項 |
| 8 | 認得只有第二版的情況；檢查 09:15 起、日期、版本 | `test_a8_*` |
| 9 | 第二版檔案被自動流程覆蓋、或建立後又被改，都會標記 | `test_a9_v2_overwritten` |

## B5. 結算及風控
| 要求 | 做法 |
|---|---|
| 不用交卷前行情，精確到秒 | 決定 5 分 K 收盤價的那一根 1 分 K，要在交卷之後才開始 |
| 保證金未知不成交 | 沒有當天保證金就不模擬成交，標人工判定 |
| 盤中風控 | 用每分鐘最差價格判斷；1 分 K 看不出先後時標人工判定 |
| 不代替平倉價 | 該分鐘沒成交、或收盤價沒確認，標人工判定，不給帳戶損益 |
| 延續餘額與資格 | `confirm-settle` 寫入後不能改；缺上一交易日資料就不能結算；出局會延續 |
| 一般與小型個股期 | 規格分開；小型一律人工判定，白名單只收 2,000 股 |
| 第一版績效比較 | 每家多一份「只照第一版」結果 |
| 遲交、太早交 | 標記時間，由主辦人決定，程式不自行認定 |

測試在 `Sim`、`Carry`。

## B6. 資料及金鑰安全
- `allow_ai_market_data` 預設 `false`，自動與手動提示詞都不含行情。
- 交卷前檢查金鑰、帳戶資料、原始行情；設定檔含金鑰會拒絕啟動。
- 唯讀介面仍只聽 `127.0.0.1`；沒有更動或開放 8000 Port；沒有下單程式碼。

測試在 `Safety`。樣式比對不能保證抓到所有形式的外洩。

## C. P1
| 要求 | 做法 |
|---|---|
| 休市日曆 | 每天重查，查不到就停止，不用前幾天的快取 |
| 限流 | 每次實際送出（含重試）都計入；對方要求等超過 30 秒就不硬試 |
| 未來時間 | 行情、K 線、旁路檔、試訂時間在未來都拒絕 |
| 測試與正式隔離 | 快照、作業、收據、狀態、帳本、紀錄分成 `test`、`live` 資料夾 |
| 單一 AI 故障 | 每家獨立執行緒；GitHub 寫入一次一個，每次最多 10 秒 |
| 作業驗證 | 加查重複段落、代號、股期清單、價格順序、明確價格或時間 |
| 截止時間 | 結算與檢查精確到 08:30:00、09:30:00；程式提早 15 秒停止送出 |

## D. 營運規則
只改了第二版檔名。下一根開盤價進場與 T1 全數停利是設定預設值，但 `rules_confirmed` 是 `false`，主辦人確認前不會產生可確認的結算。JSON＋Markdown 作業格式還沒做，等主辦人確認。

## 測試
- **120 項全過**（原有 64、新增 56）：Python 3.13 四個時區，以及 Python 3.14.6。都是 Linux 64 位元。
- 原有 64 項有調整，斷言沒有放寬：拿掉已刪除的 `window` 參數（因此少了「正式模式沒給時段」這個案例），補上新規定要求的證據與設定，`near_month` 的檢查改成檢查 `last_trading_day`。
- 反向驗證：逐一拿掉 A 九項與部分 B、C 的修正，共 17 種，測試都會失敗。
- 模擬 API：限流、斷線、逾時、重試、寫入衝突（409、422、429、503）、權限錯誤。
- 12/22 版 `watch_tx.py` 真實訂閱程式碼加假群益元件：壞代碼立刻恢復；停用時訂閱請求和原版相同；掛勾可完整還原。
- 真實 GitHub 隔離提交 8 次回讀一致（`test/arena-bridge/2026-12-25-015326/`）。寫入用 `git push`，不是寫檔 API。
- 繳交檢查對 12/23、12/24 的結果和修改前相同。

## 尚未解決或未驗證
1. 微台、個股期的群益代碼、名稱、報價；收盤後新訂閱會不會送出當天開高低收。
2. 群益累計量在日盤、夜盤交界的行為，以及和期交所日報成交量是否同一口徑。不同的話，個股期會一直「不能結算」。
3. 真實群益連線下的訂閱失敗恢復。
4. GitHub 寫檔 API 的實際寫入。
5. Windows 32 位元 Python 3.14，以及電腦上較新版的 `watch_tx.py`。
6. 富果的分 K 時間標記、量的單位、`isClose` 欄位。
7. 期交所與證交所網站在開發環境連不到，只用假資料測。
8. 沒查到期交所提供最後交易日的 API，所以由主辦人照網站填，再和行事曆推算比對。
9. 微台、個股期 K 棒由報價快照組成，兩次更新之間的個別成交價可能看不到。
10. 冷門個股期若超過 20 秒沒更新、之後量變了又跨分鐘，會算缺資料。這是刻意偏嚴。
11. 現股當沖資格（可否先買後賣、先賣後買）沒有資料來源，沒有檢查。
12. 富果限流只在單一程式內計算，不要同時執行 `run` 和 `probe`。
13. 自動結算只認固定句型，多數自由寫法仍要人工判定；程式還沒有輸入人工判定結果的功能。

## 要主辦人決定
1. 進場價（建議下一根 1 分 K 開盤價）和 T1 全數停利，是否確認？
2. 四家改用 JSON＋Markdown 格式，是否確認？
3. 群益、富果是否允許把行情交給 AI？
4. `題目.md` 寫「網路延遲幾分鐘沒關係」，審核要求精確截止。目前遲交會標記給主辦人決定，是否改寫規則？

## Windows 實機驗收步驟
只做隔離測試。`github.mode` 保持 `test`，不設定 `ARENA_LIVE`。

**第一階段：不碰看盤程式**
1. 收盤後把 `bridge` 放進看盤程式資料夾，`config.example.json` 複製成 `config.json`，放入 `題目.md`。金鑰只設環境變數。
2. `python -c "import struct,sys;print(sys.version,struct.calcsize('P')*8)"`：應是 3.14、32。
3. `python -m unittest discover -s tests`：應是 120 項 OK（沒裝 git 會略過 5 項）。
4. `python arena_bridge.py submit-test`：應顯示 8 次回讀一致。這一步驗證 GitHub 寫檔 API。
5. 再跑一次 `submit-test`，確認建立的是新的測試資料夾，舊的沒變。
6. `python arena_bridge.py probe`：大台、現股要通過；微台、個股期應是沒有資料。確認現股第一根是 09:00。

**第二階段：加掛勾（會改看盤程式並重開一次，要主辦人另外同意）**
1. 交易日 13:50 後，先備份整個資料夾。把 `arena_tap.py` 複製到 `watch_tx.py` 旁邊。
2. `python bridge\apply_tap_patch.py watch_tx.py`：只產生 `.patched.py`。顯示錨點不符就停止回報，不要硬套。
3. 執行 `python arena_bridge.py disable`，再加 `--apply` 並重開看盤程式。確認原有頁面、處置股報價、模擬交易都正常。
4. `python arena_bridge.py enable`，再確認一次原有功能。
5. **訂閱失敗恢復**：13:50～14:50 執行 `trial-code ZZZZ99`（不存在的代碼）。確認原有報價沒有中斷，`trials.json` 顯示 `rejected`。
6. **微台與個股期**：同一時段試訂代碼，日報公布後 `verify-code`，查期交所網站後 `approve-code`。
7. 下一個交易日 09:05～13:20 跑 `probe`：微台、個股期都要是 `fresh`，價格和群益畫面逐筆核對，並確認微台和大台不同。
8. 盤中執行 `disable`、`enable` 各一次，確認看盤不受影響。

**還原**：`disable` → `python bridge\apply_tap_patch.py watch_tx.py --undo` → 重開看盤程式。

任何一步不符就停止並還原，把 `arena_data\test\logs` 的錯誤文字帶回來（不要附行情檔或金鑰）。
