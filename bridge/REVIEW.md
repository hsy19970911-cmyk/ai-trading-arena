# 給 GPT 的第二輪審核報告：比賽行情橋接（2026-12-25）

分支 `claude/arena-bridge`，**未合併、未上線**。第一輪基準 `782036b`。`main`、正式作業、歷史成績、主辦人電腦都沒有改動。

## 結論
收到的 P0 四節都已修改程式並補測試。**仍不能上線**：微台與個股期的群益代碼還沒在主辦人電腦上確認，Windows 也還沒跑過。
任務原文在「缺少必要行情時不得產生正式結」之後被截斷，後面的要求還沒收到、沒有處理。

## P0 對照
測試都在 `bridge/tests/test_arena.py`。

### 1. GitHub 交卷安全（`Submitter`）
| 要求 | 做法 | 測試 |
|---|---|---|
| 不覆蓋他人作業與歷史 | 程式只有一個寫入點，而且永遠不帶 `sha`，檔案已存在時 GitHub 會拒絕；只接受當天日期 | `test_never_overwrites`、`test_no_overwrite_code`、`test_identity` |
| 內容相同不算自己的 | 送出前先存一次性編號；檔案只有一個 commit、訊息帶該編號、SHA 相符才算 | `test_never_overwrites`、`test_race_with_other_writer` |
| 驗證日期、選手、版本、分支、所有權 | 檢查作業標頭、repo、分支；正式模式只能寫預設分支，測試模式不能寫 | `test_identity`、`test_mode_branch_stop` |
| 防重複、防逾時 | 交過就拒絕；截止前 15 秒停止送出；GitHub 時間晚於截止會標 `late` | `test_no_duplicate`、`test_deadline`、`test_late_commit_flagged` |
| 每次重試前重查 | 停用、時間、repo、權限、分支、SHA 全部重做 | `test_recheck_every_retry`、`test_deadline` |
| 只能新建 | 主辦人已決定第二版另存新檔（`選手_v2.md`），第一版不動 | `test_live_v2_is_a_new_file`、`test_live_settle_reads_both_files` |

### 2. 群益訂閱安全（`arena_tap.py`、`apply_tap_patch.py`）
| 要求 | 做法 | 測試 |
|---|---|---|
| 原有訂閱優先 | 原名單內容和順序不變，旁路只用剩下的位置 | `test_only_approved_and_base_first`、`test_base_changes_win` |
| 失敗恢復上一份完整清單 | 同一次呼叫內立刻重訂上一份成功名單；沒成功過的壞代碼停用；重新連線的失敗不誤判成壞代碼 | `test_new_code_rejected_restores_last_good`、`test_reconnect_failure_is_not_a_bad_code`、`test_bad_base_code_does_not_ban_bridge_code` |
| 盤中不試未知代碼 | 取消自動試探；人工指定，且只在 05:10–08:20、13:50–14:50 和週末無夜盤時試 | `test_trial_only_off_session` |
| 停用開關 | `DISABLED` 檔案；連續出錯 5 次也會自己停用 | `test_kill_switch_and_breaker` |
| 不影響原系統 | 看盤執行緒只放佇列，不碰檔案、不等鎖、不丟例外 | `test_never_raises_or_blocks`、`test_base_failure_keeps_original_behaviour` |

### 3. 微台與個股期（`Whitelist`、`match_daily`、`CapitalTap`）
- 白名單每筆要有代碼、完整名稱、商品、契約月份、最後交易日、比對證據和主辦人核准，缺一不可。
- 證據是期交所官方日報：開高低收要和「剛好一個商品、一個月份」完全相同。名稱含「微」不算證據。
- 大台、小台、遠月、過期、名稱不符、沒報價，一律 `unavailable`，價格留空。
- 測試：`test_micro_whitelist`、`test_micro_name_and_alias`、`test_stock_future`、`test_micro_verified_then_approved`、`test_wrong_products`。

### 4. 行情品質（`minute_states`、`bars5`、`finish`、`completeness`）
- 每分鐘分成有成交、沒成交、行情中斷、缺資料。來源無法證明「沒成交」時，一律算缺資料。
- 五分鐘都走完而且資料完整才有 5 分 K。
- 只有 `fresh` 的 `usable` 是 true；大台不是 `fresh` 就不交第二版。
- 缺行情、有看不懂的單、沒填保證金、沒有作業時，結算標「不能結算」，帳戶損益是空的。
- 測試：`test_status`、`test_minute_states`、`test_5m_only_complete`、`test_no_trade_vs_outage`、`test_ready_only_when_complete`、`test_manual_not_ready`。

## 測試結果
- 離線測試 64 個全過，四個時區各跑一次（Linux Python 3.13）。
- 用 12/22 版 `watch_tx.py` 的真實訂閱程式碼加假群益元件：壞代碼只試一次，立刻恢復完整名單；旁路沒載入或停用時，訂閱請求和原版逐筆相同；掛勾還原後與原檔相同。
- 真實 GitHub 隔離提交：四家 × 兩版共 8 次，回讀一致（`test/arena-bridge/2026-12-25-013523/`）。重複交、以及「內容相同但沒有收據」都被擋下。
- 自己複查時另外修正 3 個問題：壞代碼會連帶退訂正常的微台、斷線重連會被誤判成壞代碼、寫入成功但過了截止才確認會誤報漏交。

## 沒有驗證的部分
1. 微台與個股期的實際群益代碼、名稱、報價。收盤後新訂閱時，群益會不會送出當天的開高低收也未確認；不會的話白名單流程要改。
2. Windows 32 位元 Python 3.14，以及電腦上較新版的 `watch_tx.py`。
3. GitHub 寫檔 API 的實際寫入。開發環境禁止，隔離提交改用 `git push`，回讀走 API；電腦上要再跑 `submit-test`。
4. 富果分 K 的時間是開始還是結束、報價總量與分 K 總量是否相符（用來判斷沒成交）。零股或盤後量若造成差異超過 2%，沒成交的分鐘會被當成缺資料，該檔就不能用。
5. 期交所與證交所網站在開發環境連不到，比對邏輯是用假資料測的，欄位名稱與既有 workflow 一致。

## 已知限制
1. 既有的繳交檢查只看 `選手.md`，實測會把另存的第二版記成「沒交」；`題目.md` 也還寫「直接覆蓋同一個檔案」。修正做成 `v2_file.patch`，已測試，**等主辦人同意才套用**，套用前不能上線。
2. 行情有任何一分鐘不完整，該商品當盤就不可用、也不能結算。這是刻意偏嚴，可能常常要人工處理。
3. 自動結算只認固定句型。第一輪拿 12/24 作業試解析，17 筆只認得 4 筆，所以多數日子會是「不能結算」。
4. 小型個股期仍一律人工判定。
5. 微台、個股期 K 棒由報價快照組成，不是逐筆；看盤程式要在 08:45 前開好。
6. 結算用設定檔的起始餘額，不會自動接續前一日。

## 要主辦人決定
1. 是否套用 `v2_file.patch`（改題目檔名規定、營運規則、繳交檢查腳本）？
2. 進場價用 5 分 K 收盤價還是下一根開盤價？停利用 T1 還是 T2？
3. 作業條件是否改用固定句型？
4. GPT、Claude、Muse 維持手動貼上，還是同意付費 API？
5. 行情傳給 AI 服務商，是否符合群益、富果的授權條款？
