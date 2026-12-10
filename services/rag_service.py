"""Retrieval for the RAG proof of concept.

Two small vector stores, kept as local files (no database server):

- strength KB: child-voice sentences labelled with one VIA strength, or "無" for
  everyday sentences that show no strength. Each has an evidence_type:
  demonstrated (the child did it), intention (a sprout: wants to, not done yet)
  or none, and a source: counseling_record, seed or ai_generated_unreviewed. Used to shortlist candidate
  strengths and to give the model similar labelled examples.
- reply KB: an event, the strength it shows, and how a teacher would answer and
  help. Used as tone and approach examples, never copied word for word.

Similarity only shortlists. The final strength decision stays with the LLM,
because embeddings cannot tell "我幫助同學" from "同學幫助我" (cosine 0.96).
"""

from __future__ import annotations

import json
import os
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
# Built from student records, so kept out of Git (see .gitignore).
RAG_DATA_DIR = Path(os.getenv("RAG_DATA_DIR", PROJECT_ROOT / "data" / "private" / "rag"))

EMBEDDING_MODEL = "gemini-embedding-001"
EMBEDDING_DIM = 768
NO_STRENGTH = "無"

# Tuned on the dev split (scripts/rag/tune.py); see docs in the report.
DEFAULT_TOP_K = 12
DEFAULT_MIN_SCORE = 0.80

# "strength_kb" = real records + seeds + AI-generated sentences;
# "strength_kb_real" = real records + seeds only (for the comparison experiment).
STRENGTH_STORE_ENV = "RAG_STRENGTH_STORE"
REPLY_STORE_ENV = "RAG_REPLY_STORE"


def strength_store_name() -> str:
    return os.getenv(STRENGTH_STORE_ENV, "strength_kb").strip() or "strength_kb"


def reply_store_name() -> str:
    return os.getenv(REPLY_STORE_ENV, "reply_kb").strip() or "reply_kb"


class RagUnavailable(RuntimeError):
    pass


def rag_enabled() -> bool:
    return os.getenv("AI_MODE", "").strip().lower() == "rag"


def embed_texts(texts: list[str], api_key: str, batch_size: int = 100) -> np.ndarray:
    """Embed texts with Gemini and L2-normalise them, so dot product = cosine."""
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=api_key)
    config = types.EmbedContentConfig(task_type="SEMANTIC_SIMILARITY", output_dimensionality=EMBEDDING_DIM)
    vectors: list[list[float]] = []
    for start in range(0, len(texts), batch_size):
        batch = texts[start : start + batch_size]
        result = client.models.embed_content(model=EMBEDDING_MODEL, contents=batch, config=config)
        vectors.extend(embedding.values for embedding in result.embeddings)
    matrix = np.array(vectors, dtype=np.float32)
    norms = np.linalg.norm(matrix, axis=1, keepdims=True)
    return matrix / np.maximum(norms, 1e-12)


def save_store(name: str, items: list[dict[str, Any]], vectors: np.ndarray) -> None:
    RAG_DATA_DIR.mkdir(parents=True, exist_ok=True)
    with (RAG_DATA_DIR / f"{name}.jsonl").open("w", encoding="utf-8") as handle:
        for item in items:
            handle.write(json.dumps(item, ensure_ascii=False) + "\n")
    np.save(RAG_DATA_DIR / f"{name}.npy", vectors.astype(np.float32))


@lru_cache(maxsize=8)
def load_store(name: str) -> tuple[list[dict[str, Any]], np.ndarray]:
    items_path = RAG_DATA_DIR / f"{name}.jsonl"
    vectors_path = RAG_DATA_DIR / f"{name}.npy"
    if not items_path.exists() or not vectors_path.exists():
        raise RagUnavailable(f"找不到 RAG 資料庫 {name}，請先執行 scripts/rag/build_all.py。")
    with items_path.open(encoding="utf-8") as handle:
        items = [json.loads(line) for line in handle if line.strip()]
    vectors = np.load(vectors_path)
    if len(items) != len(vectors):
        raise RagUnavailable(f"RAG 資料庫 {name} 的資料筆數和向量數不一致，請重新建立。")
    return items, vectors


def _top_matches(name: str, query_vector: np.ndarray, top_k: int, *, exclude_student: str = "", allowed=None):
    items, vectors = load_store(name)
    scores = vectors @ query_vector
    order = np.argsort(-scores)
    matches = []
    for index in order:
        item = items[int(index)]
        # Generated paraphrases list the students whose sentences inspired them.
        if exclude_student and (
            item.get("student_id") == exclude_student or exclude_student in item.get("derived_from_students", ())
        ):
            continue
        if allowed is not None and not allowed(item):
            continue
        matches.append({**item, "score": float(scores[int(index)])})
        if len(matches) >= top_k:
            break
    return matches


def search_strengths(
    query_vector: np.ndarray,
    *,
    top_k: int = DEFAULT_TOP_K,
    min_score: float = DEFAULT_MIN_SCORE,
    exclude_student: str = "",
    store: str | None = None,
) -> dict[str, Any]:
    """Return similar labelled examples and a score per candidate strength.

    exclude_student keeps a student's own records out of the results, so the
    evaluation never finds the answer to a test sentence in the knowledge base.
    """
    matches = _top_matches(store or strength_store_name(), query_vector, top_k, exclude_student=exclude_student)
    votes: dict[str, float] = defaultdict(float)
    best: dict[str, float] = {}
    for match in matches:
        label = match["label"]
        votes[label] += match["score"]
        best[label] = max(best.get(label, 0.0), match["score"])
    weight = _label_weights(store or strength_store_name()) if os.getenv("RAG_VOTE", "sum") == "balanced" else {}
    candidates = [
        {"strength_name": label, "vote": round(vote, 3), "best_score": round(best[label], 3)}
        for label, vote in sorted(votes.items(), key=lambda pair: -pair[1] * weight.get(pair[0], 1.0))
        if label != NO_STRENGTH and best[label] >= min_score
    ]
    top_score = matches[0]["score"] if matches else 0.0
    return {
        "candidates": candidates,
        "examples": matches,
        "top_score": round(top_score, 3),
        "nearest_is_none": bool(matches) and matches[0]["label"] == NO_STRENGTH,
    }


@lru_cache(maxsize=8)
def _label_weights(store: str) -> dict[str, float]:
    """Class-balanced voting (RAG_VOTE=balanced): divide votes by sqrt(examples per strength),
    so frequent strengths such as 勤奮 do not crowd rare ones out of the candidates."""
    items, _ = load_store(store)
    counts: dict[str, int] = defaultdict(int)
    for item in items:
        if item.get("evidence_type", "demonstrated") == "demonstrated":
            counts[item["label"]] += 1
    return {label: 1 / n**0.5 for label, n in counts.items() if n}


def rank_by_definition(query_vector: np.ndarray) -> list[str]:
    """Strength names ordered by their closest definition text (data/strength definitions only).

    Labelled examples miss the right strength for about 1 in 6 sentences; the
    definitions catch some of those. Returns [] when the store is not built.
    """
    try:
        items, vectors = load_store("strength_defs")
    except RagUnavailable:
        return []
    scores = vectors @ query_vector
    best: dict[str, float] = {}
    for item, score in zip(items, scores):
        best[item["label"]] = max(best.get(item["label"], -1.0), float(score))
    return sorted(best, key=lambda name: -best[name])


def search_replies(
    query_vector: np.ndarray, strengths: list[str], *, top_k: int = 3, exclude_student: str = ""
) -> list[dict[str, Any]]:
    """Teacher reply examples: similar situations, preferring the candidate strengths.

    Hand-written seeds have no strength and are always eligible, so difficult
    situations (giving up, anger) still find an approach.
    """
    wanted = set(strengths)
    if not wanted:
        return _top_matches(reply_store_name(), query_vector, top_k, exclude_student=exclude_student)
    preferred = _top_matches(
        reply_store_name(),
        query_vector,
        top_k,
        exclude_student=exclude_student,
        allowed=lambda item: item.get("strength") in wanted or not item.get("strength"),
    )
    if len(preferred) >= top_k:
        return preferred
    seen = {item["id"] for item in preferred}
    extra = _top_matches(
        reply_store_name(), query_vector, top_k, exclude_student=exclude_student, allowed=lambda item: item["id"] not in seen
    )
    return (preferred + extra)[:top_k]


def format_strength_examples(result: dict[str, Any], limit: int = 6) -> str:
    lines = []
    for example in result["examples"][:limit]:
        kind = example.get("evidence_type")
        label = example["label"]
        if kind == "intention":
            label = f"{label}（萌芽：只是想做，還沒做到）"
        elif label == NO_STRENGTH and example.get("near"):
            label = f"無（看起來像{example['near']}，但不是孩子本人做到）"
        lines.append(f"- 「{example['text']}」→ {label}（相似度 {example['score']:.2f}）")
    return "\n".join(lines) if lines else "（沒有相似例句）"


def format_reply_examples(examples: list[dict[str, Any]]) -> str:
    lines = []
    for example in examples:
        lines.append(
            f"- 情境：{example['event']}｜品格：{example.get('strength') or '無'}\n"
            f"  老師回應：{example['reply']}\n  做法：{example.get('approach', '')}"
        )
    return "\n".join(lines) if lines else "（沒有相似的老師回應）"
