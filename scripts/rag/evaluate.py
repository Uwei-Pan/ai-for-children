"""Compare the baseline prompt with RAG, and RAG on real data with RAG on real + generated data.

    python scripts/rag/evaluate.py                  # all three variants, 3 runs each
    python scripts/rag/evaluate.py --retrieval      # retrieval only: k / threshold sweep, no LLM calls

Variants:
- baseline   : the full 24-strength reference in the prompt (what the app did before)
- rag_real   : RAG over teacher records + hand-written seeds only
- rag        : RAG over the same plus AI-generated sentences (source=ai_generated_unreviewed)

Test set (never contains generated data):
- Teacher-labelled records rewritten into child voice, up to PER_STRENGTH per
  strength. RAG searches with that student's records excluded, and also skips
  generated paraphrases written from that student's sentences.
- data/rag/eval_authored.json: hand-written contrast items in three classes:
  demonstrated (有品格), intention (萌芽) and none (someone else did it, negation,
  everyday talk). Not in any knowledge base.

Every variant uses a neutral child with no past cases, so only the strength
reference differs.
"""

import argparse
import json
import os
import random
import statistics
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from common import PROJECT_ROOT, RAG_DATA_DIR, RAG_SEED_DIR, parallel_map, require_api_key, write_json
from services.ai_service import _analyze_with_gemini
from services.rag_service import REPLY_STORE_ENV, STRENGTH_STORE_ENV, embed_texts, load_store, search_strengths

PER_STRENGTH = 5
EVAL_CHILD = {"child_id": "eval_child", "name": "小朋友"}
REPORT_PATH = PROJECT_ROOT / "docs" / "rag_eval_report.md"
REPORT_PATH_ENV = "RAG_EVAL_REPORT"

VARIANTS = {
    "baseline": {"mode": "baseline", "strength_store": "strength_kb", "reply_store": "reply_kb", "definitions": 0},
    "rag_real": {"mode": "rag", "strength_store": "strength_kb_real", "reply_store": "reply_kb_real", "definitions": 0},
    "rag": {"mode": "rag", "strength_store": "strength_kb", "reply_store": "reply_kb", "definitions": 0},
    "rag_def": {"mode": "rag", "strength_store": "strength_kb", "reply_store": "reply_kb", "definitions": 1},
    "rag_def_fb": {"mode": "rag", "strength_store": "strength_kb", "reply_store": "reply_kb", "definitions": 1,
                   "fallback": 0.86},
    "rag_def_fb88": {"mode": "rag", "strength_store": "strength_kb", "reply_store": "reply_kb", "definitions": 1,
                     "fallback": 0.88},
    "rag_ex12": {"mode": "rag", "strength_store": "strength_kb", "reply_store": "reply_kb", "definitions": 0,
                 "examples": 12},
    "rag_teacher": {"mode": "rag", "strength_store": "strength_kb", "reply_store": "reply_kb", "definitions": 0,
                    "style": "teacher"},
    "rag_grouped": {"mode": "rag", "strength_store": "strength_kb", "reply_store": "reply_kb", "definitions": 0,
                    "style": "grouped"},
    "rag_tg12": {"mode": "rag", "strength_store": "strength_kb", "reply_store": "reply_kb", "definitions": 0,
                 "style": "teacher_grouped", "examples": 12},
    "setfit_llm": {"mode": "rag", "strength_store": "strength_kb", "reply_store": "reply_kb", "definitions": 0,
                   "candidates": "setfit"},
    "setfit_ex": {"mode": "rag", "strength_store": "strength_kb", "reply_store": "reply_kb", "definitions": 0,
                  "candidates": "setfit", "setfit_examples": True},
    "baseline_flash": {"mode": "baseline", "strength_store": "strength_kb", "reply_store": "reply_kb", "definitions": 0,
                       "model": "gemini-3.5-flash"},
    "rag_full": {"mode": "rag", "strength_store": "strength_kb", "reply_store": "reply_kb", "definitions": 0,
                 "full_defs": True},
    "rag_bal": {"mode": "rag", "strength_store": "strength_kb", "reply_store": "reply_kb", "definitions": 0,
                "vote": "balanced", "top_k": 30},
    "rag_reply": {"mode": "rag", "strength_store": "strength_kb", "reply_store": "reply_kb", "definitions": 0,
                  "reply_hint": True},
    "rag_flash": {"mode": "rag", "strength_store": "strength_kb", "reply_store": "reply_kb", "definitions": 0,
                  "model": "gemini-3.5-flash"},
}
VARIANT_NAMES = {
    "baseline": "現在的做法",
    "rag_real": "RAG（只用真實資料）",
    "rag": "RAG（真實＋生成資料）",
    "rag_def": "RAG（真實＋生成＋定義候選）",
    "rag_def_fb": "RAG（定義候選＋低信心退回 0.86）",
    "rag_def_fb88": "RAG（定義候選＋低信心退回 0.88）",
    "rag_ex12": "RAG（相似例句 12 句）",
    "rag_teacher": "RAG（提示依循老師標註習慣）",
    "rag_grouped": "RAG（例句依品格彙整）",
    "rag_tg12": "RAG（老師習慣＋彙整＋12 句）",
    "setfit_llm": "SetFit 找候選＋LLM 判斷",
    "setfit_ex": "SetFit 找候選＋相似例句＋LLM 判斷",
    "baseline_flash": "現在的做法（gemini-3.5-flash）",
    "rag_flash": "RAG（gemini-3.5-flash）",
    "rag_full": "24 項定義＋相似例句",
    "rag_bal": "RAG（品格平衡投票，k=30）",
    "rag_reply": "RAG（回覆提醒：簡短＋一個問題）",
}
RECORD_TYPE = "輔導紀錄改寫"


def expected_class(test: dict) -> str:
    if test.get("expected_sprout"):
        return "intention"
    return "demonstrated" if test["expected"] else "none"


def build_test_set() -> list[dict]:
    authored = json.loads((RAG_SEED_DIR / "eval_authored.json").read_text(encoding="utf-8"))["items"]
    tests = [
        {
            "id": f"authored-{i}",
            "text": item["text"],
            "expected": item["expected"],
            "expected_sprout": item.get("expected_sprout", []),
            "type": item["type"],
            "student_id": "",
        }
        for i, item in enumerate(authored)
    ]
    items, _ = load_store("strength_kb_real")
    by_label = defaultdict(list)
    for item in items:
        if item["source"] == "counseling_record":
            by_label[item["label"]].append(item)
    rng = random.Random(7)
    for label, group in sorted(by_label.items()):
        rng.shuffle(group)
        for item in group[:PER_STRENGTH]:
            tests.append({
                "id": item["id"],
                "text": item["text"],
                "expected": [label],
                "expected_sprout": [],
                "type": RECORD_TYPE,
                "student_id": item["student_id"],
            })
    for test in tests:
        test["class"] = expected_class(test)
    return tests


def _use_variant(name: str) -> str:
    config = VARIANTS[name]
    os.environ[STRENGTH_STORE_ENV] = config["strength_store"]
    os.environ[REPLY_STORE_ENV] = config["reply_store"]
    os.environ["RAG_DEFINITION_CANDIDATES"] = str(config["definitions"])
    os.environ["RAG_FALLBACK_SCORE"] = str(config.get("fallback", 0))
    os.environ["RAG_PROMPT_STYLE"] = config.get("style", "default")
    os.environ["RAG_CANDIDATE_SOURCE"] = config.get("candidates", "vector")
    os.environ["RAG_REPLY_HINT"] = "1" if config.get("reply_hint") else "0"
    os.environ["RAG_VOTE"] = config.get("vote", "sum")
    os.environ["RAG_TOP_K"] = str(config.get("top_k", 12))
    os.environ["RAG_WITH_FULL_DEFS"] = "1" if config.get("full_defs") else "0"
    os.environ["GEMINI_MODEL"] = config.get("model", "gemini-3.5-flash-lite")
    os.environ["RAG_SETFIT_EXAMPLES"] = "1" if config.get("setfit_examples") else "0"
    os.environ.setdefault("SETFIT_PREDICTIONS", str(RAG_DATA_DIR / "setfit_predictions.json"))
    os.environ["RAG_EXAMPLE_COUNT"] = str(config.get("examples", 6))
    return config["mode"]


def retrieval_sweep(tests: list[dict]) -> list[dict]:
    """Candidate recall for each store, k and threshold (no LLM calls)."""
    vectors = embed_texts([t["text"] for t in tests], require_api_key())
    pairs = list(zip(tests, vectors))
    rows = []
    for store in ("strength_kb_real", "strength_kb"):
        for top_k in (8, 12, 20, 30):
            for threshold in (0.75, 0.80, 0.85):
                for max_candidates in (3, 5):
                    hits, sizes, none_sizes = [], [], []
                    for test, vector in pairs:
                        found = search_strengths(
                            vector, top_k=top_k, min_score=threshold, exclude_student=test["student_id"], store=store
                        )
                        names = [c["strength_name"] for c in found["candidates"]][:max_candidates]
                        wanted = set(test["expected"]) | set(test["expected_sprout"])
                        if wanted:
                            hits.append(bool(set(names) & wanted))
                            sizes.append(len(names))
                        else:
                            none_sizes.append(len(names))
                    rows.append({
                        "store": store, "top_k": top_k, "threshold": threshold, "max_candidates": max_candidates,
                        "recall": statistics.mean(hits), "avg_candidates": statistics.mean(sizes),
                        "none_avg_candidates": statistics.mean(none_sizes),
                    })
    print("資料庫              k  門檻  上限  候選命中率  平均候選數  無品格題平均候選數")
    for row in rows:
        print(
            f"{row['store']:<18} {row['top_k']:>2}  {row['threshold']:.2f}  {row['max_candidates']:>3}  "
            f"{row['recall']:>9.1%}  {row['avg_candidates']:>9.2f}  {row['none_avg_candidates']:>14.2f}"
        )
    write_json(RAG_DATA_DIR / "retrieval_sweep.json", rows)
    return rows


def run_one(args: tuple[dict, str, str]) -> dict:
    test, mode, api_key = args
    for attempt in range(4):
        try:
            started = time.perf_counter()
            result = _analyze_with_gemini(
                EVAL_CHILD, test["text"], api_key, [], mode=mode, exclude_student=test["student_id"]
            )
            break
        except Exception as exc:
            if attempt == 3:
                return {**test, "error": str(exc)[:200]}
            time.sleep(3 * (attempt + 1))
    return {
        **test,
        "predicted": [item["strength_name"] for item in result["detected_strengths"]],
        "sprouts": [item["strength_name"] for item in result.get("sprout_strengths", [])],
        "reply": result["reply_to_child"],
        "usage": result.get("usage", {}),
        "candidates": [c["strength_name"] for c in result.get("rag", {}).get("candidates", [])],
        "wall_ms": int((time.perf_counter() - started) * 1000),
    }


def predicted_class(row: dict) -> str:
    if row["predicted"]:
        return "demonstrated"
    return "intention" if row["sprouts"] else "none"


def is_correct(row: dict) -> bool:
    if row["class"] == "demonstrated":
        return bool(set(row["predicted"]) & set(row["expected"]))
    if row["class"] == "intention":
        return not row["predicted"] and bool(set(row["sprouts"]) & set(row["expected_sprout"]))
    return not row["predicted"] and not row["sprouts"]


def error_cause(row: dict) -> str:
    """For a wrong RAG answer: was the right strength never retrieved, or did the LLM decide wrongly?"""
    wanted = set(row["expected"]) | set(row["expected_sprout"])
    if wanted and not (set(row["candidates"]) & wanted):
        return "檢索漏掉正確品格"
    if row["class"] == "none":
        return "LLM 把沒有品格判成有" if row["predicted"] else "LLM 把沒有品格判成萌芽"
    if row["class"] == "intention" and row["predicted"]:
        return "LLM 把萌芽判成做到了"
    if not row["predicted"] and not row["sprouts"]:
        return "候選有對，LLM 沒選"
    return "候選有對，LLM 選了別的"


def _mean(values):
    values = list(values)
    return statistics.mean(values) if values else 0.0


def summarize(rows: list[dict]) -> dict:
    ok = [r for r in rows if "error" not in r]
    demonstrated = [r for r in ok if r["class"] == "demonstrated"]
    records = [r for r in demonstrated if r["type"] == RECORD_TYPE]
    authored_pos = [r for r in demonstrated if r["type"] != RECORD_TYPE]
    sprouts = [r for r in ok if r["class"] == "intention"]
    nones = [r for r in ok if r["class"] == "none"]
    authored = [r for r in ok if r["type"] != RECORD_TYPE]
    usage = [r["usage"] for r in ok if r.get("usage")]
    summary = {
        "n": len(rows),
        "errors": len(rows) - len(ok),
        "record_hit": _mean(is_correct(r) for r in records),
        "authored_hit": _mean(is_correct(r) for r in authored_pos),
        "sprout_correct": _mean(is_correct(r) for r in sprouts),
        "sprout_token_leak": _mean(bool(r["predicted"]) for r in sprouts),
        "none_correct": _mean(is_correct(r) for r in nones),
        "none_token_leak": _mean(bool(r["predicted"]) for r in nones),
        "three_way_accuracy": _mean(predicted_class(r) == r["class"] for r in authored),
        "prompt_tokens": _mean(u.get("prompt_tokens", 0) for u in usage),
        "output_tokens": _mean(u.get("output_tokens", 0) for u in usage),
        "latency_ms": statistics.median(r["wall_ms"] for r in ok) if ok else 0,
        "reply_chars": _mean(len(r["reply"]) for r in ok),
    }
    if any(r["candidates"] for r in ok):
        wanted_rows = [r for r in ok if r["class"] != "none"]
        summary["candidate_recall"] = _mean(
            bool(set(r["candidates"]) & (set(r["expected"]) | set(r["expected_sprout"]))) for r in wanted_rows
        )
    by_type = defaultdict(list)
    for r in ok:
        by_type[r["type"]].append(is_correct(r))
    summary["by_type"] = {k: (statistics.mean(v), len(v)) for k, v in sorted(by_type.items())}
    return summary


METRICS = [
    ("record_hit", "老師標註紀錄：品格命中率", "pct"),
    ("authored_hit", "人工對照題「做到了」：命中率", "pct"),
    ("sprout_correct", "萌芽題：判成正確的萌芽", "pct"),
    ("sprout_token_leak", "萌芽題：誤判成做到了（會誤給代幣，越低越好）", "pct"),
    ("none_correct", "無品格題：正確判成沒有", "pct"),
    ("none_token_leak", "無品格題：誤判成做到了（會誤給代幣，越低越好）", "pct"),
    ("three_way_accuracy", "人工對照題三分類正確率（做到了／萌芽／沒有）", "pct"),
    ("candidate_recall", "檢索候選命中率（正確品格有在候選裡）", "pct"),
    ("prompt_tokens", "平均輸入 tokens", "num"),
    ("output_tokens", "平均輸出 tokens", "num"),
    ("latency_ms", "回應時間中位數（毫秒，含檢索）", "num"),
    ("reply_chars", "平均回覆字數", "num"),
]


def _combine(summaries: list[dict]) -> dict:
    combined: dict = {}
    for key, _, _ in METRICS:
        values = [s[key] for s in summaries if key in s]
        if values:
            combined[key] = (statistics.mean(values), min(values), max(values))
    combined["by_type"] = {}
    for kind in summaries[0]["by_type"]:
        values = [s["by_type"][kind][0] for s in summaries if kind in s["by_type"]]
        combined["by_type"][kind] = (statistics.mean(values), min(values), max(values), summaries[0]["by_type"][kind][1])
    return combined


def write_report(tests: list[dict], runs: list[dict], sweep: list[dict] | None) -> None:
    report_path = Path(os.getenv(REPORT_PATH_ENV) or REPORT_PATH)
    names = list(runs[0]["summaries"])
    combined = {name: _combine([run["summaries"][name] for run in runs]) for name in names}

    def fmt(triple, kind):
        if triple is None:
            return "—"
        mean, low, high = triple
        if kind == "num":
            return f"{mean:.0f}"
        return f"{mean:.1%}（{low:.0%}–{high:.0%}）" if len(runs) > 1 else f"{mean:.1%}"

    counts = Counter(t["type"] for t in tests)
    header = "| 指標 | " + " | ".join(VARIANT_NAMES[n] for n in names) + " |"
    lines = [
        "# RAG POC 評估結果",
        "",
        f"產生時間：{datetime.now():%Y-%m-%d %H:%M}　模型：Gemini 3.5 Flash Lite（thinking minimal）　Embedding：gemini-embedding-001",
        "",
        f"每個版本重複跑 {len(runs)} 次，表格為平均值，括號內為最低到最高。",
        "",
        f"測試題共 {len(tests)} 題，全部不是 AI 生成資料：",
        f"- 老師標註的輔導紀錄（改寫成孩子口吻）{counts[RECORD_TYPE]} 題。檢索時排除同一位學生的紀錄，"
        "以及由這位學生的句子延伸生成的例句（leave-one-student-out）。",
        f"- 人工撰寫的對照題 {len(tests) - counts[RECORD_TYPE]} 題，分成做到了、萌芽、沒有三類。"
        "這些題目由 Claude 在這次工作中撰寫，尚待老師確認。",
        "",
        header,
        "|---|" + "---|" * len(names),
    ]
    for key, label, kind in METRICS:
        lines.append(f"| {label} | " + " | ".join(fmt(combined[n].get(key), kind) for n in names) + " |")

    lines += ["", "## 各類題目答對率", "", "| 題型 | " + " | ".join(VARIANT_NAMES[n] for n in names) + " | 題數 |",
              "|---|" + "---|" * (len(names) + 1)]
    for kind in combined[names[0]]["by_type"]:
        cells = [fmt(combined[n]["by_type"].get(kind, (0, 0, 0, 0))[:3], "pct") for n in names]
        lines.append(f"| {kind} | " + " | ".join(cells) + f" | {combined[names[0]]['by_type'][kind][3]} |")

    lines += ["", "## 三分類混淆表（人工對照題，所有次數合計）", ""]
    labels = {"demonstrated": "做到了", "intention": "萌芽", "none": "沒有"}
    for name in names:
        matrix = Counter()
        for run in runs:
            for row in run["results"][name]:
                if "error" not in row and row["type"] != RECORD_TYPE:
                    matrix[(row["class"], predicted_class(row))] += 1
        lines += [f"**{VARIANT_NAMES[name]}**（列：正確答案，欄：模型判斷）", "",
                  "| | 判成做到了 | 判成萌芽 | 判成沒有 |", "|---|---|---|---|"]
        for truth in labels:
            lines.append(f"| {labels[truth]} | " + " | ".join(str(matrix[(truth, guess)]) for guess in labels) + " |")
        lines.append("")

    rag_names = [n for n in names if n != "baseline"]
    if rag_names:
        lines += ["## RAG 判錯的原因（所有次數合計）", "", "| 原因 | " + " | ".join(VARIANT_NAMES[n] for n in rag_names) + " |",
                  "|---|" + "---|" * len(rag_names)]
        causes = {n: Counter() for n in rag_names}
        for run in runs:
            for name in causes:
                for row in run["results"][name]:
                    if "error" not in row and not is_correct(row):
                        causes[name][error_cause(row)] += 1
        for cause in sorted({c for counter in causes.values() for c in counter}):
            lines.append(f"| {cause} | " + " | ".join(str(causes[n][cause]) for n in rag_names) + " |")

    if sweep:
        lines += ["", "## 檢索參數掃描（不呼叫 LLM，候選上限 5）", "",
                  "| 資料庫 | k | 門檻 | 候選命中率 | 平均候選數 | 無品格題平均候選數 |", "|---|---|---|---|---|---|"]
        for row in sweep:
            if row["max_candidates"] == 5:
                lines.append(
                    f"| {row['store']} | {row['top_k']} | {row['threshold']:.2f} | "
                    f"{row['recall']:.1%} | {row['avg_candidates']:.2f} | {row['none_avg_candidates']:.2f} |"
                )

    results = runs[0]["results"]
    by_id = {name: {row["id"]: row for row in results[name]} for name in names}

    def show(row):
        if not row or "error" in row:
            return "（錯誤）"
        parts = []
        if row["predicted"]:
            parts.append("做到：" + "、".join(row["predicted"]))
        if row["sprouts"]:
            parts.append("萌芽：" + "、".join(row["sprouts"]))
        return "；".join(parts) or "無"

    lines += ["", "## 人工對照題逐題結果（第 1 次）", "",
              "| 句子 | 正確答案 | " + " | ".join(VARIANT_NAMES[n] for n in names) + " |", "|---|---|" + "---|" * len(names)]
    for test in tests:
        if test["type"] == RECORD_TYPE:
            continue
        answer = ("做到：" + "、".join(test["expected"])) if test["expected"] else (
            ("萌芽：" + "／".join(test["expected_sprout"])) if test["expected_sprout"] else "無")
        lines.append(f"| {test['text']} | {answer} | " + " | ".join(show(by_id[n].get(test["id"])) for n in names) + " |")

    lines += ["", "## 回覆對照（第 1 次，萌芽與主詞相反題）", ""]
    for test in tests:
        if test["type"] not in ("萌芽", "對照-主詞相反"):
            continue
        lines.append(f"**{test['text']}**（{test['type']}）")
        for name in names:
            lines.append(f"- {VARIANT_NAMES[name]}：{by_id[name].get(test['id'], {}).get('reply', '')}")
        lines.append("")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--retrieval", action="store_true", help="只跑檢索參數掃描，不呼叫 LLM")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--repeat", type=int, default=3, help="重複跑幾次取平均（LLM 每次結果不同）")
    parser.add_argument("--variants", default="baseline,rag_real,rag")
    parser.add_argument("--dataset", choices=["test", "dev", "holdout", "all", "group_a", "group_b"], default="test", help="dev = 調參數用的開發集")
    args = parser.parse_args()
    if args.dataset == "dev":
        from tune_dev import build_dev_set

        tests = build_dev_set()
    elif args.dataset in ("all", "group_a", "group_b"):
        from tune_dev import build_all_records

        tests = build_all_records(None if args.dataset == "all" else args.dataset[-1])
    elif args.dataset == "holdout":
        from tune_dev import build_holdout_set

        tests = build_holdout_set()
    else:
        tests = build_test_set()
    print(f"測試題 {len(tests)} 題：", dict(Counter(t["class"] for t in tests)))
    sweep = retrieval_sweep(tests) if args.retrieval or args.dataset == "test" else None
    if args.retrieval:
        return
    api_key = require_api_key()
    variants = [v.strip() for v in args.variants.split(",") if v.strip()]
    runs = []
    for rep in range(args.repeat):
        results, summaries = {}, {}
        for name in variants:
            mode = _use_variant(name)
            rows = parallel_map(run_one, [(t, mode, api_key) for t in tests], workers=args.workers)
            results[name] = rows
            summaries[name] = summarize(rows)
        runs.append({"results": results, "summaries": summaries})
        print(f"第 {rep + 1} 次：", {
            n: {k: round(summaries[n][k], 3) for k in ("record_hit", "sprout_correct", "none_token_leak", "three_way_accuracy")}
            for n in summaries
        }, flush=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M")
        write_json(RAG_DATA_DIR / f"eval_results_{stamp}.json", {"runs": runs})
        write_report(tests, runs, sweep)
    print(f"報告：{os.getenv(REPORT_PATH_ENV) or REPORT_PATH}")


if __name__ == "__main__":
    main()
