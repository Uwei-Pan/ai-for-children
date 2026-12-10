"""Blind A/B comparison of the replies two versions gave to the same child sentence.

    python scripts/rag/judge_replies.py [eval_results_*.json] [variant_a] [variant_b]

Gemini sees the child's sentence and two replies in random order, without
knowing which version wrote which, and picks the better reply for a primary
school child (or a tie), naming the main reason. It also flags replies that add
details the child did not say. All runs in the file are used.

Aggregate counts go to docs/experiments/reply_judge_<a>_vs_<b>.md (no
sentences); per-item verdicts stay in data/private/rag/.
"""

import json
import random
import sys
from collections import Counter
from datetime import datetime

from common import PROJECT_ROOT, RAG_DATA_DIR, gemini_json, parallel_map, write_json

REASONS = {
    "specific": "更具體地肯定孩子做的事",
    "warm": "更溫暖、更像老師",
    "honest": "沒有誇大或亂給品格",
    "faithful": "沒有加入孩子沒說的細節",
    "concise": "更簡短、孩子讀得懂",
    "guide": "更能引導下一步或繼續說",
    "other": "其他",
}


def judge(pair: dict) -> dict:
    flip = random.Random(pair["key"]).random() < 0.5
    first, second = (pair["b"], pair["a"]) if flip else (pair["a"], pair["b"])
    prompt = f"""你是國小輔導老師。下面是孩子在聊天時說的話，以及兩個 AI 版本的回覆。請判斷哪一個回覆比較適合國小孩子。

好的回覆：具體肯定孩子真的做到的事、語氣溫暖、不誇大也不亂說孩子有某個品格、不加入孩子沒說的細節、簡短好懂，適時引導孩子多說一點或想下一步。

孩子說：「{pair['text']}」
回覆一：「{first}」
回覆二：「{second}」

只回傳 JSON：{{"better": "1" 或 "2" 或 "tie", "reason": "{'/'.join(REASONS)}" 其中一個, "adds_details_1": true/false, "adds_details_2": true/false}}"""
    try:
        out = gemini_json(prompt, max_output_tokens=300)
    except Exception as exc:  # keep going; count as unclear
        return {**pair, "winner": "error", "reason": str(exc)[:80]}
    better = str(out.get("better", "tie"))
    if better == "tie" or better not in ("1", "2"):
        winner = "tie"
    else:
        winner = ("b" if better == "1" else "a") if flip else ("a" if better == "1" else "b")
    adds_first, adds_second = bool(out.get("adds_details_1")), bool(out.get("adds_details_2"))
    adds_a, adds_b = (adds_second, adds_first) if flip else (adds_first, adds_second)
    return {**pair, "winner": winner, "reason": out.get("reason", "other"), "adds_a": adds_a, "adds_b": adds_b}


def main() -> None:
    path, variant_a, variant_b = sys.argv[1], sys.argv[2], sys.argv[3]
    runs = json.loads(open(path, encoding="utf-8").read())["runs"]
    pairs = []
    for n, run in enumerate(runs):
        b_by_id = {r["id"]: r for r in run["results"][variant_b]}
        for row in run["results"][variant_a]:
            other = b_by_id.get(row["id"])
            if other and row.get("reply") and other.get("reply"):
                pairs.append({"key": f"{n}-{row['id']}", "text": row["text"], "type": row["type"],
                              "a": row["reply"], "b": other["reply"]})
    verdicts = parallel_map(judge, pairs, workers=12)
    write_json(RAG_DATA_DIR / f"reply_judge_{variant_a}_vs_{variant_b}.json", verdicts)

    wins = Counter(v["winner"] for v in verdicts)
    reasons = {side: Counter(v["reason"] for v in verdicts if v["winner"] == side) for side in ("a", "b")}
    adds_a = sum(v.get("adds_a", False) for v in verdicts)
    adds_b = sum(v.get("adds_b", False) for v in verdicts)
    total = len(verdicts)
    lines = [
        f"# 回覆品質盲測：{variant_a} vs {variant_b}",
        "",
        f"產生時間：{datetime.now():%Y-%m-%d %H:%M}　資料：`{path.split('/')[-1]}`（{len(runs)} 次，共 {total} 組）",
        "",
        "Gemini 看到孩子的話和兩個回覆，順序隨機，不知道是哪個版本寫的。評審本身也是 LLM，數字僅供參考。",
        "",
        "| 結果 | 組數 | 比例 |",
        "|---|---|---|",
        f"| {variant_a} 較好 | {wins['a']} | {wins['a'] / total:.0%} |",
        f"| {variant_b} 較好 | {wins['b']} | {wins['b'] / total:.0%} |",
        f"| 差不多 | {wins['tie']} | {wins['tie'] / total:.0%} |",
        "",
        f"加入孩子沒說的細節：{variant_a} {adds_a} 則（{adds_a / total:.0%}），{variant_b} {adds_b} 則（{adds_b / total:.0%}）。",
        "",
        "| 勝出的主要原因 | " + f"{variant_a} 勝 | {variant_b} 勝 |",
        "|---|---|---|",
    ]
    for key, label in REASONS.items():
        lines.append(f"| {label} | {reasons['a'][key]} | {reasons['b'][key]} |")
    out = PROJECT_ROOT / "docs" / "experiments" / f"reply_judge_{variant_a}_vs_{variant_b}.md"
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
