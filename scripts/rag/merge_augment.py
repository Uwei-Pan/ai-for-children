"""Combine real records with AI-generated sentences into the stores the app uses.

    strength_kb_real + augment.json  ->  strength_kb
    reply_kb_real    + augment.json  ->  reply_kb

Generated rows keep source="ai_generated_unreviewed". Paraphrases were written
from a sample of real sentences, so each one lists the students behind that
sample (derived_from_students): leave-one-student-out evaluation skips them for
those students, the same way it skips the students' own records.
"""

import json
import random
from collections import defaultdict

import numpy as np

from build_augment import AUGMENT_PATH, SOURCE
from common import require_api_key
from services.rag_service import NO_STRENGTH, embed_texts, load_store, save_store


def _with_types(items: list[dict]) -> list[dict]:
    for item in items:
        item.setdefault("evidence_type", "none" if item["label"] == NO_STRENGTH else "demonstrated")
    return items


def paraphrase_sources(real_items: list[dict]) -> dict[str, list[str]]:
    """Recreate build_augment's per-label sample to see which students it came from."""
    by_label = defaultdict(list)
    for item in real_items:
        if item["source"] == "counseling_record":
            by_label[item["label"]].append(item)
    students = {}
    for label, rows in by_label.items():
        texts = [row["text"] for row in rows]
        sample = random.Random(label).sample(texts, min(12, len(texts)))
        student_of = {row["text"]: row["student_id"] for row in rows}
        students[label] = sorted({student_of[text] for text in sample})
    return students


def main() -> None:
    api_key = require_api_key()
    augment = json.loads(AUGMENT_PATH.read_text(encoding="utf-8"))

    real_items, real_vectors = load_store("strength_kb_real")
    real_items = _with_types([dict(item) for item in real_items])
    save_store("strength_kb_real", real_items, real_vectors)  # now carries evidence_type
    sources = paraphrase_sources(real_items)

    seen = {item["text"] for item in real_items}
    generated = []
    for group in ("paraphrase", "contrast", "daily", "confusable"):
        for index, row in enumerate(augment.get(group, [])):
            text = str(row["text"]).strip()
            if not text or text in seen:
                continue
            seen.add(text)
            item = {**row, "id": f"gen-{group}-{index}", "text": text, "source": SOURCE, "student_id": ""}
            if group == "paraphrase":
                item["derived_from_students"] = sources.get(row["label"], [])
            generated.append(item)
    vectors = embed_texts([item["text"] for item in generated], api_key)
    save_store("strength_kb", real_items + generated, np.vstack([real_vectors, vectors]))

    reply_items, reply_vectors = load_store("reply_kb_real")
    extra = [
        {"id": f"gen-reply-{i}", "source": SOURCE, "student_id": "", **row}
        for i, row in enumerate(augment.get("replies", []))
    ]
    extra_vectors = embed_texts([row["event"] for row in extra], api_key)
    save_store("reply_kb", list(reply_items) + extra, np.vstack([reply_vectors, extra_vectors]))

    counts = defaultdict(int)
    for item in real_items + generated:
        counts[(item["source"], item["evidence_type"])] += 1
    print("品格資料庫：", len(real_items) + len(generated), dict(counts))
    print("老師回覆資料庫：", len(reply_items) + len(extra), f"（生成 {len(extra)}）")


if __name__ == "__main__":
    main()
