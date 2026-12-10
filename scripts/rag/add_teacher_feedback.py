"""Add teacher-confirmed sentences to the RAG strength store.

    python scripts/rag/add_teacher_feedback.py

Only feedback a teacher marked as shareable (no names or other identifying
details) is used; those sentences are sent to the embeddings API. Each
confirmed strength becomes one example (source "teacher_feedback"); 「無」
becomes a no-strength example. Running it again replaces the earlier
feedback rows, so corrections are picked up. build_all.py runs it last.
"""

import numpy as np

from common import require_api_key
from services.feedback_service import list_shareable_feedback
from services.rag_service import NO_STRENGTH, embed_texts, load_store, save_store

SOURCE = "teacher_feedback"
STORE = "strength_kb"


def main() -> None:
    items, vectors = load_store(STORE)
    keep = [i for i, item in enumerate(items) if item.get("source") != SOURCE]
    items = [items[i] for i in keep]
    vectors = vectors[keep]

    new_items = []
    for row in list_shareable_feedback():
        for label in row["teacher_labels"]:
            new_items.append({
                "id": f"feedback-{row['id']}-{label}",
                "text": row["evidence_text"],
                "label": label,
                "evidence_type": "none" if label == NO_STRENGTH else "demonstrated",
                "source": SOURCE,
                "student_id": row["child_id"],
            })
    if new_items:
        unique = sorted({item["text"] for item in new_items})
        vec_of = dict(zip(unique, embed_texts(unique, require_api_key())))
        vectors = np.vstack([vectors, np.array([vec_of[item["text"]] for item in new_items])])
        items += new_items
    save_store(STORE, items, vectors)
    print(f"老師回饋例句：{len(new_items)} 筆；品格資料庫共 {len(items)} 筆")


if __name__ == "__main__":
    main()
