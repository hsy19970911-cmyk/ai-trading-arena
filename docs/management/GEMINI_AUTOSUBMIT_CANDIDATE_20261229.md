# Gemini 交卷修正版候選 2026-12-29
主辦人 03:09 批准此次由 Dot 接手修正；僅獨立分支，未合併 main、未啟用正式排程、不呼叫 Gemini/Fugle/期交所、不變更任何正式作業或秘密。
## 修正
- 呼叫模型前先核時段、交易日、同日首版存在／尚未有第二版與兩個 live 開關；production 不接受假時鐘或測試 ID。
- 最後 PUT 前重新取得當日台北時鐘與正確時間窗；不足45秒拒絕，實際 commit 時間與回讀檢查；寫入後讀回/時間異常標 written_unverified，傳輸不確定停止不重試。
- 第一版只新建；第二版以生成前凍結的首版 SHA CAS 更新，缺首版/已有二版/日期或 AI 不符/競態拒絕；初版保守限制第二版三交易區段原文不變、只准更新說明。模型自行輸出，不替模型改交易單。
- 兩版 isolated 共用指定 test-id；workflow_dispatch 預設 offline，無 cron，真隔離及 production 各有獨立主辦人開關。過期富果 quote 不當作今日昨收；缺資料標待確認。保留原有呼叫上限，無新費用。
## 實際測試（本機隔離 Linux Python 3.12.16）
`PYTHONPATH=<isolated pytest> python -B -m pytest -q -p no:cacheprovider test_gemini_submit.py test_gemini_safety.py` → **55 passed in 0.14s**（原測試經新保守口徑調整30項＋新25項）。假 Gemini、假 GitHub、假報價與時鐘；零真實模型／券商／GitHub交卷。完整測試碼已交。
SHA256: gemini_submit.py b3157506caaf2cfa651a8d381cef935eb0fedc2ab9e1df7e431f1673995d3207; test_gemini_submit.py c19bd864a8d877edcf86a1a29c1bc38834efb0f179c5fbf75b1fa8f884d844ca; test_gemini_safety.py 805d6f7f20fc80788c8eb6f03a2eb75a0bdcb1c6d7fe743f16a949708bb510fd; gemini-autosubmit.yml a04d58d31f56ee3e76d56b273c2cc341206b072b0c290eba132de8d0aceb66c3.
## 仍待
獨立審查、GitHub Actions實際離線入口；主辦人確認金鑰現有免費額度與同一隔離 test-id 的兩版真實回讀（不新增費用，另批准），再單獨決定 production。GitHub cron 可能延遲數小時，須有可靠觸發方式和手動備援；現階段不能宣稱 12/29 自動交卷已運作。原本 submission_check.py 不在本次修改範圍。
