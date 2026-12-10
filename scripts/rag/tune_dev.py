"""Compare retrieval methods on the development set only (never the test set).

    python scripts/rag/tune_dev.py              # candidate recall per method (cheap)

Development set: for each strength, the next PER_STRENGTH teacher-labelled
records after the ones evaluate.py uses for testing, plus the hand-written
items in data/rag/dev_authored.json. Retrieval always excludes the test
sentence's own student, as in evaluate.py.

Methods (all on the app's strength_kb store):
- vote_sum   : top-k examples, sum of similarity per strength (current)
- vote_max   : top-k examples, best similarity per strength
- vote_top3  : top-k examples, mean of the 3 best similarities per strength
- bm25       : vector ranking fused with character-bigram BM25 (reciprocal rank fusion)
- definition : + the closest strength by definition as an extra candidate
- rewrite    : Gemini first restates the sentence as "what the child did", then retrieval
Results go to data/private/rag/tune_dev.json and docs/rag_tuning.md.
"""

import json
import math
import random
import statistics
from collections import Counter, defaultdict
from datetime import datetime

import numpy as np

from common import PROJECT_ROOT, RAG_DATA_DIR, RAG_SEED_DIR, gemini_json, parallel_map, require_api_key, write_json
from evaluate import PER_STRENGTH, RECORD_TYPE, expected_class
from services.rag_service import NO_STRENGTH, embed_texts, load_store, rank_by_definition

STORE = "strength_kb"
REWRITE_CACHE = RAG_DATA_DIR / "dev_rewrites.json"


def build_dev_set() -> list[dict]:
    authored = json.loads((RAG_SEED_DIR / "dev_authored.json").read_text(encoding="utf-8"))["items"]
    dev = [
        {"id": f"dev-authored-{i}", "text": it["text"], "expected": it["expected"],
         "expected_sprout": it.get("expected_sprout", []), "type": it["type"], "student_id": ""}
        for i, it in enumerate(authored)
    ]
    items, _ = load_store("strength_kb_real")
    by_label = defaultdict(list)
    for item in items:
        if item["source"] == "counseling_record":
            by_label[item["label"]].append(item)
    rng = random.Random(7)  # same shuffle as evaluate.build_test_set, so [:PER_STRENGTH] is the test part
    for label, group in sorted(by_label.items()):
        rng.shuffle(group)
        for item in group[PER_STRENGTH : 2 * PER_STRENGTH]:
            dev.append({"id": item["id"], "text": item["text"], "expected": [label], "expected_sprout": [],
                        "type": RECORD_TYPE, "student_id": item["student_id"]})
    for row in dev:
        row["class"] = expected_class(row)
    return dev


def build_holdout_set() -> list[dict]:
    """Fresh records (the 11th-15th per strength after the same shuffle), used once to confirm a setting."""
    items, _ = load_store("strength_kb_real")
    by_label = defaultdict(list)
    for item in items:
        if item["source"] == "counseling_record":
            by_label[item["label"]].append(item)
    rng = random.Random(7)
    rows = []
    for label, group in sorted(by_label.items()):
        rng.shuffle(group)
        for item in group[2 * PER_STRENGTH : 3 * PER_STRENGTH]:
            rows.append({"id": item["id"], "text": item["text"], "expected": [label], "expected_sprout": [],
                         "type": RECORD_TYPE, "student_id": item["student_id"], "class": "demonstrated"})
    return rows


def student_groups() -> dict[str, str]:
    """Split students into groups A (tuning) and B (confirmation) with similar record counts."""
    items, _ = load_store("strength_kb_real")
    counts = Counter(it["student_id"] for it in items if it["source"] == "counseling_record")
    groups, totals = {}, {"a": 0, "b": 0}
    for student, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])):
        g = min(totals, key=totals.get)
        groups[student] = g
        totals[g] += n
    return groups


def build_all_records(group: str | None = None) -> list[dict]:
    """Every teacher-labelled record (leave-one-student-out); group "a"/"b" keeps one half of the students."""
    items, _ = load_store("strength_kb_real")
    groups = student_groups() if group else {}
    return [
        {"id": it["id"], "text": it["text"], "expected": [it["label"]], "expected_sprout": [],
         "type": RECORD_TYPE, "student_id": it["student_id"], "class": "demonstrated"}
        for it in items
        if it["source"] == "counseling_record" and (not group or groups.get(it["student_id"]) == group)
    ]


def _bigrams(text: str) -> list[str]:
    chars = [c for c in text if not c.isspace()]
    return [a + b for a, b in zip(chars, chars[1:])] or chars


class BM25:
    def __init__(self, texts: list[str], k1: float = 1.2, b: float = 0.75):
        self.docs = [Counter(_bigrams(t)) for t in texts]
        self.lengths = [sum(d.values()) for d in self.docs]
        self.avg = statistics.mean(self.lengths)
        df = Counter(term for d in self.docs for term in d)
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}
        self.k1, self.b = k1, b

    def scores(self, query: str) -> np.ndarray:
        terms = set(_bigrams(query))
        out = np.zeros(len(self.docs), dtype=np.float32)
        for i, (doc, length) in enumerate(zip(self.docs, self.lengths)):
            s = 0.0
            for t in terms:
                f = doc.get(t)
                if f:
                    s += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * length / self.avg))
            out[i] = s
        return out


def _allowed(items: list[dict], student: str) -> np.ndarray:
    return np.array([
        not student or (it.get("student_id") != student and student not in it.get("derived_from_students", ()))
        for it in items
    ])


def candidates(method: str, vector: np.ndarray, text: str, student: str, *, k: int, limit: int, bm25: BM25) -> list[str]:
    items, vectors = load_store(STORE)
    mask = _allowed(items, student)
    vec_scores = np.where(mask, vectors @ vector, -1.0)
    order = np.argsort(-vec_scores)[:k]
    per_label = defaultdict(list)
    if method == "bm25":
        lex = np.where(mask, bm25.scores(text), -1.0)
        lex_order = np.argsort(-lex)[:k]
        fused = defaultdict(float)
        for rank, i in enumerate(order):
            fused[int(i)] += 1 / (60 + rank)
        for rank, i in enumerate(lex_order):
            fused[int(i)] += 1 / (60 + rank)
        for i, score in fused.items():
            per_label[items[i]["label"]].append(score)
        ranked = sorted(per_label, key=lambda lab: -sum(per_label[lab]))
    else:
        for i in order:
            if vec_scores[i] >= 0.80:
                per_label[items[int(i)]["label"]].append(float(vec_scores[i]))
        if method == "vote_max":
            key = lambda lab: -max(per_label[lab])
        elif method == "vote_top3":
            key = lambda lab: -statistics.mean(sorted(per_label[lab], reverse=True)[:3])
        else:
            key = lambda lab: -sum(per_label[lab])
        ranked = sorted(per_label, key=key)
    names = [n for n in ranked if n != NO_STRENGTH][:limit]
    return names


def rewrite(text: str) -> str:
    prompt = f"""把孩子的這句話改寫成一句簡短的描述，只寫「孩子本人實際做了什麼行為」。
- 如果是別人做的、只是想做、沒做到或只是閒聊，就照實寫出來（例如「同學幫孩子撿書」「孩子想要幫助同學，還沒做」「孩子在說午餐吃什麼」）。
- 不要加品格名稱，不要評價。
孩子說：「{text}」
只回傳 JSON：{{"behavior": "..."}}"""
    return str(gemini_json(prompt).get("behavior") or text)


def main() -> None:
    api_key = require_api_key()
    dev = build_dev_set()
    print(f"開發集 {len(dev)} 題：", dict(Counter(r["class"] for r in dev)))
    cache = json.loads(REWRITE_CACHE.read_text(encoding="utf-8")) if REWRITE_CACHE.exists() else {}
    todo = [r["text"] for r in dev if r["text"] not in cache]
    for text, out in zip(todo, parallel_map(rewrite, todo, workers=6)):
        cache[text] = out
    write_json(REWRITE_CACHE, cache)

    vectors = embed_texts([r["text"] for r in dev], api_key)
    rewritten = embed_texts([cache[r["text"]] for r in dev], api_key)
    items, _ = load_store(STORE)
    bm25 = BM25([it["text"] for it in items])

    configs = [
        ("vote_sum", "目前做法：相似例句加總", 12, 5, False, False),
        ("vote_sum", "例句 k=30 加總", 30, 5, False, False),
        ("vote_max", "例句 k=30 取最大值", 30, 5, False, False),
        ("vote_top3", "例句 k=30 取前三平均", 30, 5, False, False),
        ("bm25", "混合 BM25（字詞比對）", 12, 5, False, False),
        ("vote_sum", "加總 + 1 個定義候選", 12, 5, True, False),
        ("vote_sum", "改寫查詢", 12, 5, False, True),
        ("vote_sum", "改寫查詢 + 1 個定義候選", 12, 5, True, True),
        ("bm25", "混合 BM25 + 1 個定義候選", 12, 5, True, False),
    ]
    rows = []
    for method, label, k, limit, use_def, use_rewrite in configs:
        hits, sizes = [], []
        for row, vec, rvec in zip(dev, vectors, rewritten):
            want = set(row["expected"]) | set(row["expected_sprout"])
            if not want:
                continue
            q = rvec if use_rewrite else vec
            text = cache[row["text"]] if use_rewrite else row["text"]
            names = candidates(method, q, text, row["student_id"], k=k, limit=limit, bm25=bm25)
            if use_def:
                for name in rank_by_definition(q):
                    if name not in names:
                        names.append(name)
                        break
            hits.append(bool(set(names) & want))
            sizes.append(len(names))
        rows.append({"label": label, "recall": statistics.mean(hits), "avg_candidates": statistics.mean(sizes)})
        print(f"{label:<24} 候選命中率 {rows[-1]['recall']:.1%}  平均候選 {rows[-1]['avg_candidates']:.2f}")
    write_json(RAG_DATA_DIR / "tune_dev.json", rows)
    base = rows[0]["recall"]
    lines = [
        "# RAG 檢索方法比較（開發集）",
        "",
        f"產生時間：{datetime.now():%Y-%m-%d %H:%M}。開發集 {len(dev)} 題，和測試集不重疊；這裡只比較「正確品格有沒有出現在候選裡」，不呼叫判斷用的 LLM。",
        "",
        "| 方法 | 候選命中率 | 和目前做法相比 | 平均候選數 |",
        "|---|---|---|---|",
    ]
    for row in rows:
        lines.append(f"| {row['label']} | {row['recall']:.1%} | {row['recall'] - base:+.1%} | {row['avg_candidates']:.2f} |")
    (PROJECT_ROOT / "docs" / "rag_tuning.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
