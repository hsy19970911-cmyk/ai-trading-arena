# Gemini 真實隔離交卷驗收（2026-12-29 03:20 台北）
**兩版真實隔離交卷通過，不是正式競賽、不啟用正式排程。**
主辦人 03:09 許可 Dot 修正 Gemini 候選；03:16 確認現有 Gemini API 金鑰免費階層並批准一次兩版隔離（最多6次、429停，不新增費用）。不使用其他 AI 代寫，不請求真行情、不交易、不讀其他選手今日計畫。
## 驗收時間線
- 初版候選 `3a39c1d356aa3e3ed6cfb382d1cfd2a7ee92af6c` 分支 `dot/gemini-autosubmit-fix-20261229`；[GitHub 離線 CI 52366466212](https://github.com/hsy19970911-cmyk/ai-trading-arena/actions/runs/52366466212) 55 tests 全過。
- 首次隔離真實 run [52366942066](https://github.com/hsy19970911-cmyk/ai-trading-arena/actions/runs/52366942066) 03:18 失敗：urllib 對 `題目.md` 的 Unicode 路徑未 percent-encode，於讀題目階段 UnicodeEncodeError，尚未呼叫 Gemini（0次），無檔案寫入。
- 修正後候選 `a0762b3fee2b468099c2086e9f58f7f27b18eb45`：GitHub Contents 路徑與 ref 正確編碼，補中文題目與前日檢討 URL 回歸測試。重跑同一分支 [52367240197](https://github.com/hsy19970911-cmyk/ai-trading-arena/actions/runs/52367240197) **success**；56 tests passed，三個程式 / 測試 SHA256 匹配，零真實行情 API。只用既有 Gemini 秘密，合計 4 次模型呼叫（2＋2），未超核准6次，無429；第一個失敗 run 0 次。沒有查閱帳單，免費階層由主辦人確認。
## 真實回執（歷史模擬日期 12/28，非今日正式交卷）
唯一隔離路徑：`test/gemini-autosubmit/dot-approved-20261229-0316/2026-12-28/gemini.md`，兩版同一路徑。
| 版別 | 真實 commit 時間（台北） | Commit SHA | Blob SHA | 回讀 |
|---|---|---|---|---|
| 第一版 | 2026-12-29 03:19:55 | 2f5f822e1e58bc5cb53209fe1dbdc03ae2e0c8c7 | 1b8b1002c89ce6962d507c943b9209c8cc6ba8b3 | 通過 |
| 第二版 | 2026-12-29 03:20:03 | e8dcc719af172b4ee729022dd897dbbe3424c713 | 03b9f25024da622570b649d2f8e08d84fbd8d9ad | 通過 |
Dot 另行按兩個 commit 回讀，兩版日期均 2026-12-28、AI=Gemini、皆為無交易單的隔離模型原文，main 同一隔離路徑現為第二版；第一版 Git 歷史保留。12/29 正式 Gemini 作業未建立。
## 還未批准／下一步
- 候選分支未合併 main；不得直接啟用正式排程或舊 trading-plan.yml。12/29 正式交卷仍需主辦人明確核准；真實模擬策略品質、今日行情來源及時間新鮮度未驗收。兩版隔離成功只證明 Gemini 真實生成、GitHub 新建/條件更新與回讀機制。GitHub schedule 實際可能晚數小時，需在合法時段的可靠觸發與手動備份，禁止提前或補造。
- 目前 candidate 一次性真實測試兩個 workflow **僅限指定分支及自身檔案 push**，run_attempt==1，均不應合併 main。只審核候選核心腳本、測試與暫不啟用的原 workflow 改動。不得重新調用真人 API 或擴大費用，除非另行同意。
