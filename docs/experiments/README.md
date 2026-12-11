# RAG 實驗紀錄

每一份都是 `scripts/rag/evaluate.py` 產生的原始報告，結論整理在 `docs/rag_tuning.md`。

| 檔案 | 資料 | 比較什麼 |
|---|---|---|
| `rag_eval_definitions.md` | 測試集（建立開發集之前） | 定義候選 |
| `rag_eval_dev.md`、`rag_eval_dev2.md` | 開發集 | 定義候選、低信心退回 |
| `rag_eval_final.md` | 測試集 | 低信心退回的最終驗證（沒有重現） |
| `rag_eval_dev3.md` | 開發集 | 提示詞寫法 |
| `rag_eval_dev_setfit*.md` | 開發集 | SetFit＋LLM、SetFit＋例句、mpnet |
| `rag_eval_holdout.md` | 保留集 | SetFit＋LLM |
| `rag_eval_setfit_final.md` | 測試集 | SetFit＋LLM 的最終驗證（沒有重現） |
| `rag_eval_dev_flash.md`、`rag_eval_holdout_flash.md` | 開發集、保留集 | gemini-3.5-flash |
| `rag_eval_all_records.md` | 全部 1,233 句老師標註紀錄 | 現在的做法 vs RAG（大樣本） |
| `rag_eval_group_a*.md` | A 組學生（629 句） | 五種設定、SetFit |
| `rag_eval_group_b.md` | B 組學生（604 句） | A 組最佳設定的確認 |
| `rag_eval_group_a_bal.md`、`rag_eval_group_b_bal.md` | A、B 組 | 品格平衡投票 |
| `rag_error_review_*_all.md` | 全部 1,233 句 | 判錯題目盲測複查 |
| `reply_judge_baseline_vs_rag.md` | 測試集 × 3 次 | 回覆品質盲測 |
| `reply_judge_rag_vs_rag_reply_*.md`、`rag_eval_*_reply.md` | 開發集、保留集 | 回覆提醒 |
