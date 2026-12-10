"""Build the teacher reply knowledge base.

Two sources:
1. data/rag/reply_seeds.json: hand-written difficult situations (giving up,
   anger, conflict, low mood) with the approach teachers used in the 114-1
   counseling records. No student data.
2. Drafts generated from the strength KB: for up to N child sentences per
   strength (already anonymised), Gemini writes a teacher-style reply and the
   approach behind it. Marked source="ai_draft" so teachers can review them.

The event text is what gets embedded, so a child's message finds replies for
similar situations.
"""

import json
import random
from collections import defaultdict

from common import RAG_DATA_DIR, RAG_SEED_DIR, gemini_json, parallel_map, require_api_key, write_json
from services.rag_service import embed_texts, load_store, save_store

DRAFTS_PATH = RAG_DATA_DIR / "reply_drafts.json"
PER_STRENGTH = 10
BATCH_SIZE = 25

DRAFT_PROMPT = """你是有經驗的國中小輔導老師。下面每一筆是孩子說的一句話，以及這句話展現的品格。
請為每一筆寫：
- reply：老師會怎麼回應孩子。溫暖、具體指出孩子做到的行為，最多 2 句、50 字以內，可以帶一個簡單的問題。不要說教，不要誇大，不要提到品格名稱。
- approach：這個回應背後的做法，15 字以內（例如「具體肯定行為，邀請說出方法」）。

輸入（JSON 陣列）：
{items}

只輸出 JSON 陣列，每一筆：{{"id": "...", "reply": "...", "approach": "..."}}"""


def pick_events() -> list[dict]:
    items, _ = load_store("strength_kb_real")
    by_label = defaultdict(list)
    for item in items:
        if item["source"] == "counseling_record":
            by_label[item["label"]].append(item)
    rng = random.Random(42)
    picked = []
    for label, group in sorted(by_label.items()):
        rng.shuffle(group)
        picked.extend(group[:PER_STRENGTH])
    return picked


def draft_batch(batch: list[dict]) -> list[dict]:
    payload = [{"id": item["id"], "text": item["text"], "strength": item["label"]} for item in batch]
    result = gemini_json(DRAFT_PROMPT.format(items=json.dumps(payload, ensure_ascii=False)))
    return result if isinstance(result, list) else []


def main() -> None:
    api_key = require_api_key()
    events = pick_events()
    drafts = json.loads(DRAFTS_PATH.read_text(encoding="utf-8")) if DRAFTS_PATH.exists() else {}
    todo = [event for event in events if event["id"] not in drafts]
    batches = [todo[i : i + BATCH_SIZE] for i in range(0, len(todo), BATCH_SIZE)]
    for rows in parallel_map(draft_batch, batches, workers=4):
        for row in rows:
            if isinstance(row, dict) and row.get("id") and row.get("reply"):
                drafts[row["id"]] = {"reply": row["reply"].strip(), "approach": str(row.get("approach") or "").strip()}
    write_json(DRAFTS_PATH, drafts)

    entries = []
    for index, seed in enumerate(json.loads((RAG_SEED_DIR / "reply_seeds.json").read_text(encoding="utf-8"))["items"]):
        entries.append({"id": f"reply-seed-{index}", "source": "seed", "student_id": "", **seed})
    for event in events:
        draft = drafts.get(event["id"])
        if not draft:
            continue
        entries.append({
            "id": f"reply-{event['id']}",
            "source": "ai_draft",
            "student_id": event["student_id"],
            "event": event["text"],
            "strength": event["label"],
            "reply": draft["reply"],
            "approach": draft["approach"],
        })
    vectors = embed_texts([entry["event"] for entry in entries], api_key)
    save_store("reply_kb_real", entries, vectors)
    seeds = sum(1 for e in entries if e["source"] == "seed")
    print(f"老師回覆資料庫：{len(entries)} 筆（人工整理 {seeds} 筆、AI 草稿 {len(entries) - seeds} 筆）")


if __name__ == "__main__":
    main()
