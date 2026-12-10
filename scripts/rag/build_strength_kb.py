"""Build the strength knowledge base.

1. Take the teacher-labelled, already anonymised cases in
   data/student_strength_profiles.json (third person, teacher wording).
2. Rewrite each one into what a child might type in the chat (first person,
   colloquial), because the KB is searched with children's own sentences.
   Gemini may mark a case unusable when it is not the child's own behaviour.
3. Add the hand-written seeds in data/rag/strength_seeds.json (rare strengths
   and "無" examples).
4. Embed everything and save to data/private/rag/strength_kb.{jsonl,npy}.

Rewrites are cached in data/private/rag/rewrites.json, so re-running is cheap.
"""

import json
import re

from common import (
    PROFILES_PATH,
    RAG_DATA_DIR,
    RAG_SEED_DIR,
    gemini_json,
    parallel_map,
    require_api_key,
    write_json,
)
from services.rag_service import embed_texts, save_store

REWRITE_CACHE = RAG_DATA_DIR / "rewrites.json"
BATCH_SIZE = 40

REWRITE_PROMPT = """你要把輔導老師寫的「學生優勢觀察紀錄」改寫成「學生自己在聊天時可能會打的一句話」。

規則：
- 第一人稱「我」，像國小高年級到國中生的口語，15 到 40 個字。
- 只保留和每筆資料 label 指定的品格有關的那件事，不要加入紀錄裡沒有的內容。
- 不要出現任何人名或代號（例如 B生、某生、C生），一律改成「同學」「朋友」「老師」「妹妹」等稱呼。
- 不要出現品格名稱本身，也不要評價自己（不要說「我很有毅力」），只描述做了什麼。
- 如果紀錄不是在描述這位學生自己做的具體行為（例如只有成績、只有老師的評語、主要在講別人），usable 設為 false，text 留空。

輸入（JSON 陣列）：
{items}

只輸出 JSON 陣列，每一筆：{{"id": "...", "usable": true 或 false, "text": "..."}}"""

NAME_CODE = re.compile(r"[A-Z]\s*生|某生")


def load_cases() -> list[dict]:
    data = json.loads(PROFILES_PATH.read_text(encoding="utf-8"))
    cases, seen = [], set()
    for student in data["students"]:
        sid = student["student_id"]
        for label, items in student.get("strength_cases", {}).items():
            for index, item in enumerate(items):
                description = (item.get("description") or "").strip()
                key = (label, description)
                if not description or key in seen:
                    continue
                seen.add(key)
                cases.append({"id": f"{sid}-{label}-{index}", "student_id": sid, "label": label, "description": description})
    return cases


def rewrite_batch(batch: list[dict]) -> list[dict]:
    payload = [{"id": c["id"], "label": c["label"], "description": c["description"][:300]} for c in batch]
    prompt = REWRITE_PROMPT.format(items=json.dumps(payload, ensure_ascii=False))
    result = gemini_json(prompt)
    return result if isinstance(result, list) else []


def main() -> None:
    require_api_key()
    cases = load_cases()
    cache = json.loads(REWRITE_CACHE.read_text(encoding="utf-8")) if REWRITE_CACHE.exists() else {}
    todo = [c for c in cases if c["id"] not in cache]
    print(f"{len(cases)} 筆案例，需要改寫 {len(todo)} 筆")
    batches = [todo[i : i + BATCH_SIZE] for i in range(0, len(todo), BATCH_SIZE)]
    for results in parallel_map(rewrite_batch, batches, workers=4):
        for row in results:
            if isinstance(row, dict) and row.get("id"):
                cache[row["id"]] = {"usable": bool(row.get("usable")), "text": str(row.get("text") or "").strip()}
    write_json(REWRITE_CACHE, cache)

    items = []
    for case in cases:
        rewrite = cache.get(case["id"])
        if not rewrite or not rewrite["usable"] or not rewrite["text"]:
            continue
        text = NAME_CODE.sub("同學", rewrite["text"])
        items.append({
            "id": case["id"],
            "text": text,
            "label": case["label"],
            "source": "counseling_record",
            "student_id": case["student_id"],
            "original": case["description"],
        })

    seeds = json.loads((RAG_SEED_DIR / "strength_seeds.json").read_text(encoding="utf-8"))["examples"]
    for index, seed in enumerate(seeds):
        items.append({"id": f"seed-{index}", "text": seed["text"], "label": seed["label"], "source": "seed", "student_id": ""})

    print(f"可用 {len(items)} 筆（其中種子 {len(seeds)} 筆），開始轉成向量…")
    vectors = embed_texts([item["text"] for item in items], require_api_key())
    save_store("strength_kb_real", items, vectors)
    print(f"已存到 {RAG_DATA_DIR}/strength_kb_real.*（再跑 merge_augment.py 產生含生成資料的 strength_kb）")


if __name__ == "__main__":
    main()
