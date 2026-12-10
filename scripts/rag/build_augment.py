"""Generate extra knowledge-base sentences with Gemini (never used in the evaluation set).

Everything written here carries source="ai_generated_unreviewed" so it can be
told apart from teacher records and reviewed later. Output (cached, so re-runs
only fill gaps): data/private/rag/augment.json

1. Paraphrases: more child-voice ways to say a labelled sentence, so every
   strength has about TARGET_PER_STRENGTH demonstrated examples.
2. Contrasts per strength: intentions ("我希望…", a sprout), subject reversed
   ("同學幫我…", no strength) and negations ("我沒有…", no strength).
3. Everyday chat with no strength.
4. Confusable pairs: sentences that look like strength A but are really B.
5. Teacher replies: several ways to answer common situations.
"""

import json
import random
from collections import defaultdict

from common import RAG_DATA_DIR, gemini_json, parallel_map, require_api_key, write_json
from services.rag_service import load_store
from services.strength_service import get_strength_definition_by_name

AUGMENT_PATH = RAG_DATA_DIR / "augment.json"
TARGET_PER_STRENGTH = 60
SOURCE = "ai_generated_unreviewed"

STRENGTHS = [
    "創造力", "好奇心", "判斷力", "喜愛學習", "洞察力", "勇敢", "勤奮", "真誠", "熱誠", "愛與被愛", "仁慈",
    "社交智慧", "團體合作", "公平", "領導力", "寬恕", "謙遜", "審慎", "自我規範", "欣賞美好", "感激", "希望",
    "幽默", "靈性",
]

CONFUSABLE_PAIRS = [
    ("仁慈", "社交智慧"), ("社交智慧", "仁慈"), ("勤奮", "自我規範"), ("自我規範", "勤奮"),
    ("勤奮", "喜愛學習"), ("喜愛學習", "勤奮"), ("好奇心", "喜愛學習"), ("喜愛學習", "好奇心"),
    ("判斷力", "審慎"), ("審慎", "判斷力"), ("希望", "勤奮"), ("真誠", "勇敢"), ("勇敢", "真誠"),
    ("洞察力", "社交智慧"), ("團體合作", "領導力"), ("領導力", "團體合作"), ("仁慈", "愛與被愛"),
    ("感激", "仁慈"),
]

REPLY_EVENTS = [
    "主動幫助別人", "照顧弟弟妹妹或家人", "跟同學吵架很生氣", "考試考不好很難過", "作業太難想放棄",
    "被老師罵覺得委屈", "被同學排擠或取笑", "心情低落不想說話", "做錯事後主動道歉", "很努力終於學會",
    "說出想做到某件事（萌芽）", "同學或家人幫助了自己", "第一次嘗試很緊張", "跟朋友和好", "對新東西很好奇",
    "很期待某個活動", "覺得自己什麼都做不好", "跟家人或朋友分享開心的事",
]

CHILD_STYLE = "像國小高年級到國中的孩子在聊天時打的一句話，口語、第一人稱，10 到 35 個字，不要有人名或代號，不要說出品格名稱。"


def _definition(name: str) -> str:
    d = get_strength_definition_by_name(name) or {}
    return f"{name}：{d.get('core_definition', '')} 注意：{d.get('not_overinterpret', '')}"


def paraphrase_task(args: tuple[str, list[str], int]) -> list[dict]:
    label, examples, count = args
    prompt = f"""請寫 {count} 句孩子「已經做到」{label} 的句子。{CHILD_STYLE}
品格定義：{_definition(label)}
參考這些老師標註過的例子的情境，但換成不同的事件和說法，不要照抄：
{json.dumps(examples[:12], ensure_ascii=False)}
只輸出 JSON 字串陣列。"""
    rows = gemini_json(prompt)
    return [{"text": t, "label": label, "evidence_type": "demonstrated", "kind": "paraphrase"} for t in rows if isinstance(t, str)]


def contrast_task(label: str) -> list[dict]:
    prompt = f"""針對品格「{label}」寫三組對照句子。{CHILD_STYLE}
品格定義：{_definition(label)}
- intention：孩子只是想要、希望或打算做到，還沒有做（例如「我希望以後能…」「我想要…」），6 句。
- reversed：做這件好事的人不是孩子，而是同學、老師或家人對孩子做的（例如「同學幫我…」），5 句。
- negation：孩子說自己沒有做到、放棄了或做相反的事，5 句。
只輸出 JSON：{{"intention": [...], "reversed": [...], "negation": [...]}}"""
    data = gemini_json(prompt)
    rows = []
    for text in data.get("intention", []):
        rows.append({"text": text, "label": label, "evidence_type": "intention", "kind": "intention"})
    for text in data.get("reversed", []):
        rows.append({"text": text, "label": "無", "evidence_type": "none", "kind": "reversed", "near": label})
    for text in data.get("negation", []):
        rows.append({"text": text, "label": "無", "evidence_type": "none", "kind": "negation", "near": label})
    return rows


def daily_task(seed: int) -> list[dict]:
    topics = ["吃東西", "天氣", "上課和考試行程", "遊戲和手機", "寵物", "家裡的事", "心情普通", "放假", "身體很累", "打招呼"]
    rng = random.Random(seed)
    picked = rng.sample(topics, 4)
    prompt = f"""寫 20 句孩子日常閒聊、沒有展現任何品格的話，主題：{"、".join(picked)}。{CHILD_STYLE}
也可以有抱怨或心情（例如「好累喔」「不想寫作業」），但不要描述幫助別人、努力、堅持等好行為。
只輸出 JSON 字串陣列。"""
    rows = gemini_json(prompt)
    return [{"text": t, "label": "無", "evidence_type": "none", "kind": "daily"} for t in rows if isinstance(t, str)]


def confusable_task(pair: tuple[str, str]) -> list[dict]:
    looks, really = pair
    prompt = f"""寫 5 句孩子已經做到的句子：表面上很像「{looks}」，但仔細看其實展現的是「{really}」。{CHILD_STYLE}
{_definition(looks)}
{_definition(really)}
只輸出 JSON：[{{"text": "...", "why": "一句話說明為什麼是{really}不是{looks}"}}]"""
    rows = gemini_json(prompt)
    return [
        {"text": r["text"], "label": really, "evidence_type": "demonstrated", "kind": "confusable", "looks_like": looks, "why": r.get("why", "")}
        for r in rows if isinstance(r, dict) and r.get("text")
    ]


def reply_task(event: str) -> list[dict]:
    prompt = f"""情境：孩子跟 AI 小幫手說了「{event}」相關的事。
請寫 4 組不同的例子，每組包含：
- event：孩子可能說的一句話（{CHILD_STYLE}）
- reply：溫暖的大哥哥大姐姐口吻回應，最多 2 句、50 字以內，具體肯定或接住情緒，最多 1 個問題，不說教、不提品格名稱
- approach：回應背後的做法，15 字以內
- strength：如果孩子已經做到某個品格，填品格名稱（只能用這些：{"、".join(STRENGTHS)}）；萌芽或沒有品格就填空字串
只輸出 JSON 陣列。"""
    rows = gemini_json(prompt)
    return [
        {"event": r["event"], "reply": r["reply"], "approach": r.get("approach", ""), "strength": r.get("strength") if r.get("strength") in STRENGTHS else "", "topic": event}
        for r in rows if isinstance(r, dict) and r.get("event") and r.get("reply")
    ]


def main() -> None:
    require_api_key()
    cache = json.loads(AUGMENT_PATH.read_text(encoding="utf-8")) if AUGMENT_PATH.exists() else {}

    items, _ = load_store("strength_kb_real")
    real = defaultdict(list)
    for item in items:
        if item["source"] == "counseling_record":
            real[item["label"]].append(item["text"])

    if "paraphrase" not in cache:
        jobs = []
        for label in STRENGTHS:
            need = TARGET_PER_STRENGTH - len(real[label])
            if need > 0:
                rng = random.Random(label)
                examples = rng.sample(real[label], min(12, len(real[label])))
                for start in range(0, need, 15):
                    jobs.append((label, examples, min(15, need - start)))
        cache["paraphrase"] = [row for rows in parallel_map(paraphrase_task, jobs) for row in rows]
        write_json(AUGMENT_PATH, cache)
    if "contrast" not in cache:
        cache["contrast"] = [row for rows in parallel_map(contrast_task, STRENGTHS) for row in rows]
        write_json(AUGMENT_PATH, cache)
    if "daily" not in cache:
        cache["daily"] = [row for rows in parallel_map(daily_task, list(range(4))) for row in rows]
        write_json(AUGMENT_PATH, cache)
    if "confusable" not in cache:
        cache["confusable"] = [row for rows in parallel_map(confusable_task, CONFUSABLE_PAIRS) for row in rows]
        write_json(AUGMENT_PATH, cache)
    if "replies" not in cache:
        cache["replies"] = [row for rows in parallel_map(reply_task, REPLY_EVENTS) for row in rows]
        write_json(AUGMENT_PATH, cache)

    for key, rows in cache.items():
        print(f"{key}: {len(rows)}")


if __name__ == "__main__":
    main()
