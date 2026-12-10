"""Second look at RAG answers that missed the teacher's label on counseling-record items.

Gemini acts as a blind judge: it sees the teacher's and the model's strength in
random order, with both definitions, without knowing which is which, and picks
the better fit (or both / neither). For "no strength" answers it is asked
whether the sentence shows the teacher's strength at all. An LLM judge is itself
imperfect, so the counts are indicative only.

    python scripts/rag/review_errors.py [eval_results_*.json] [variant] [tag]

Aggregate counts go to docs/rag_error_review_<variant>.md (no sentences). Per-item
verdicts stay in data/private/rag/error_review_<variant>.json because the sentences
are derived from student records.
"""

import glob
import json
import random
import sys
from collections import Counter
from datetime import datetime

from common import PROJECT_ROOT, RAG_DATA_DIR, gemini_json, parallel_map, write_json
from services.strength_service import get_strength_definition_by_name

VERDICTS = {
    "reasonable_better": "評審認為模型的品格比老師標註更合適",
    "reasonable": "兩個都同樣合理（判成沒有品格時：評審也認為看不出來）",
    "wrong": "評審認為老師標註比較合適（模型判錯）",
    "unclear": "兩個都不合適或資訊不足",
}
RECORD_TYPE = "輔導紀錄改寫"


def _definition(name: str) -> str:
    d = get_strength_definition_by_name(name) or {}
    return f"{name}：{d.get('core_definition', '')}（行為：{'、'.join(d.get('observable_behaviors') or [])}）"


def judge(row: dict) -> dict:
    """Blind comparison: the judge sees two labels in random order, never which is the teacher's."""
    predicted = row["predicted"][0] if row["predicted"] else ""
    teacher = row["expected"][0]
    if predicted:
        options = [teacher, predicted]
        random.Random(row["id"]).shuffle(options)
        prompt = f"""你是品格教育評審。孩子說：「{row['text']}」
兩個可能的品格：
A. {_definition(options[0])}
B. {_definition(options[1])}
只根據這句話，哪一個比較能描述孩子本人做到的行為？
- "A" 或 "B"：明顯比較合適的那一個
- "both"：兩個都同樣合理
- "neither"：兩個都不合適，或資訊不足
只回傳 JSON：{{"choice": "A|B|both|neither", "reason": "一句話"}}"""
        data = gemini_json(prompt)
        choice = str(data.get("choice", "")).strip()
        if choice in ("A", "B"):
            verdict = "wrong" if options["AB".index(choice)] == teacher else "reasonable_better"
        elif choice == "both":
            verdict = "reasonable"
        else:
            verdict = "unclear"
    else:
        prompt = f"""你是品格教育評審。孩子說：「{row['text']}」
{_definition(teacher)}
只根據這句話，看得出孩子本人實際做到上面這個品格的行為嗎？
只回傳 JSON：{{"answer": "yes|no|unclear", "reason": "一句話"}}"""
        data = gemini_json(prompt)
        answer = str(data.get("answer", "")).strip()
        verdict = {"yes": "wrong", "no": "reasonable", "unclear": "unclear"}.get(answer, "unclear")
    return {"id": row["id"], "text": row["text"], "teacher": teacher, "predicted": predicted, "verdict": verdict,
            "reason": data.get("reason", "")}


def main() -> None:
    path = sys.argv[1] if len(sys.argv) > 1 else sorted(glob.glob(str(RAG_DATA_DIR / "eval_results_*.json")))[-1]
    variant = sys.argv[2] if len(sys.argv) > 2 else "rag"
    tag = f"_{sys.argv[3]}" if len(sys.argv) > 3 else ""  # e.g. "all" for the all-records run
    runs = json.loads(open(path, encoding="utf-8").read())["runs"]
    rows = runs[0]["results"][variant]
    records = [r for r in rows if r["type"] == RECORD_TYPE and "error" not in r]
    misses = [r for r in records if not (set(r["predicted"]) & set(r["expected"]))]
    verdicts = parallel_map(judge, misses, workers=12)
    write_json(RAG_DATA_DIR / f"error_review_{variant}{tag}.json", verdicts)

    counts = Counter(v["verdict"] for v in verdicts)
    by_kind = Counter(("判成其他品格" if v["predicted"] else "判成沒有品格", v["verdict"]) for v in verdicts)
    strict = 1 - len(misses) / len(records)
    lenient = (len(records) - len(misses) + counts["reasonable"] + counts["reasonable_better"]) / len(records)
    lines = [
        "# RAG 判錯題目複查（輔導紀錄題）",
        "",
        f"產生時間：{datetime.now():%Y-%m-%d %H:%M}　資料：`{path.split('/')[-1]}` 第 1 次、版本 `{variant}`",
        "",
        f"輔導紀錄題 {len(records)} 題，RAG 的答案和老師標註不同的有 {len(misses)} 題。"
        "由 Gemini 盲測複查：兩個品格以隨機順序呈現，評審不知道哪個是老師的標註。評審本身也是 LLM，數字僅供參考；逐題結果含學生紀錄改寫的句子，只存在本機 `data/private/`。",
        "",
        "| 複查結果 | 題數 | 比例 |",
        "|---|---|---|",
    ]
    for key, label in VERDICTS.items():
        lines.append(f"| {label} | {counts[key]} | {counts[key] / max(1, len(misses)):.0%} |")
    lines += [
        "",
        "| 錯誤型態 | 模型較合適 | 兩者都合理 | 老師較合適 | 都不合適／資訊不足 |",
        "|---|---|---|---|---|",
    ]
    for kind in ("判成其他品格", "判成沒有品格"):
        cells = " | ".join(str(by_kind[(kind, key)]) for key in VERDICTS)
        lines.append(f"| {kind} | {cells} |")
    lines += [
        "",
        f"只算和老師標註完全相同：命中率 {strict:.1%}。把評審認為「模型較合適」或「兩者都合理」的也算對：{lenient:.1%}。",
        "",
    ]
    out_dir = PROJECT_ROOT / "docs" / ("experiments" if tag else "")
    (out_dir / f"rag_error_review_{variant}{tag}.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
