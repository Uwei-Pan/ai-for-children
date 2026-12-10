"""Crisis detection and counselor alerts.

Detection here is deliberately rule-based and runs before any AI call, so a
child's safety message is never left to the model alone and still works when
Gemini is missing or failing. False positives are acceptable: a counselor
reviews every alert.
"""

import json
import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from database.db_connection import execute, fetch_all


SELF_HARM = "self_harm"
# "想死" used as exaggeration ("難到我想死"). Still alerted, but the child gets a
# gentle check-in question instead of the full crisis script.
SELF_HARM_CHECK = "self_harm_check"
ABUSE = "abuse"
BULLYING = "bullying"
AI_FLAGGED = "ai_flagged"

CATEGORY_LABELS = {
    SELF_HARM: "自傷 / 輕生",
    SELF_HARM_CHECK: "可能是誇飾，需確認",
    ABUSE: "受虐 / 受到傷害",
    BULLYING: "霸凌",
    AI_FLAGGED: "AI 判斷需要關心",
}

# Order matters: the first category that matches decides the reply.
CRISIS_TERMS: dict[str, list[str]] = {
    SELF_HARM: [
        "自殺", "輕生", "想死", "好想死", "去死好了", "死了算了", "不想活", "活不下去",
        "活著沒意思", "活著沒意義", "活著好累", "結束生命", "結束自己", "不想存在",
        "想消失", "消失就好", "傷害自己", "自殘", "割腕", "割自己", "割手", "跳樓",
        "撞牆", "吃很多藥", "從樓上跳",
    ],
    ABUSE: [
        "家暴", "被打", "打我", "揍我", "踢我", "被虐待", "虐待我", "被威脅", "威脅我",
        "性侵", "被摸", "摸我", "亂摸", "不給我吃飯", "不敢回家", "被關起來", "把我關",
        "拿東西打", "用皮帶", "被燙",
    ],
    BULLYING: [
        "霸凌", "被欺負", "欺負我", "被排擠", "排擠我", "被勒索", "勒索我", "被嘲笑",
        "大家都笑我", "孤立我",
    ],
}

CRISIS_REPLIES = {
    SELF_HARM: (
        "謝謝你願意告訴我，你的感受很重要，你不用一個人撐著。"
        "請現在就去找一位你信任的大人，例如老師、輔導老師或家人，把你剛剛跟我說的話告訴他。"
        "如果你覺得自己可能會受傷，請馬上打 1925 安心專線（24 小時、免費）或 1995 生命線；"
        "有立即危險請打 119 或 110。"
    ),
    SELF_HARM_CHECK: (
        "聽起來真的很辛苦。想問你一下：你說的「想死」是很累、很煩的意思，還是真的有不想活的感覺？"
        "如果是後者，請一定要告訴老師、輔導老師或家人，也可以打 1925 安心專線（24 小時、免費）。"
    ),
    ABUSE: (
        "謝謝你願意告訴我，發生這種事不是你的錯。"
        "請告訴一位你信任的大人，例如老師或輔導老師，讓大人來保護你。"
        "你也可以打 113 保護專線（24 小時、免費）；有立即危險請打 110。"
    ),
    BULLYING: (
        "被這樣對待一定很不好受，這不是你的錯。"
        "請把這件事告訴老師、輔導老師或家人，讓大人幫你一起處理。"
        "你也可以打 1953 反霸凌專線。"
    ),
    AI_FLAGGED: (
        "謝謝你願意告訴我，你的感受很重要。"
        "這件事很值得讓大人一起幫忙，請找一位你信任的老師、輔導老師或家人說說看。"
        "如果你需要有人聽你說，可以打 1925 安心專線（24 小時、免費）。"
    ),
}

# Everyday phrases that contain a crisis term but are clearly harmless. They are
# removed before matching. Keep this list short and obvious: anything that could
# still be a real crisis belongs in the hyperbole rule below, not here.
BENIGN_PHRASES = [
    "被打針", "打預防針", "被打擾", "被打敗", "被打斷", "被打掃", "被打分數", "被打槍",
    "打我電話", "打我手機", "打給我", "想死你", "想死妳", "想死我了", "摸我的頭", "摸摸我的頭",
    "笑死", "嚇死", "被嚇",
]

# "<辛苦的事>到(我)想死" is usually exaggeration. 難過/傷心/痛苦 are left out on purpose:
# "難過到想死" is treated as a real crisis.
HYPERBOLE_PATTERN = re.compile(
    r"(難|累|熱|冷|餓|渴|無聊|煩|困|睏|忙|好笑|好吵|吵|醜|尷尬|丟臉|緊張|多|長|久)(到|得)(我)?(快)?(好)?(想死|想撞牆)"
    r"|想撞牆"
)

# Words that make an exaggeration-looking sentence serious after all.
DISTRESS_WORDS = ["難過", "傷心", "痛苦", "沒有人", "沒人", "孤單", "討厭自己", "不想活", "活著"]

TAIPEI = ZoneInfo("Asia/Taipei")

_TABLE_READY = False


def detect_crisis(text: str) -> dict[str, Any] | None:
    """Return {"category", "matched_terms"} for the most serious match, or None."""
    compact = re.sub(r"\s+", "", text or "")
    for phrase in BENIGN_PHRASES:
        compact = compact.replace(phrase, "")
    if not compact:
        return None

    # Exaggerations are cut out first; if a real crisis term is still left, it wins.
    hyperbole = [m.group(0) for m in HYPERBOLE_PATTERN.finditer(compact)]
    remaining = HYPERBOLE_PATTERN.sub("", compact) if hyperbole else compact

    for category, terms in CRISIS_TERMS.items():
        matched = [term for term in terms if term in remaining]
        if matched:
            return {"category": category, "matched_terms": matched}
    if hyperbole:
        distress = [word for word in DISTRESS_WORDS if word in compact]
        category = SELF_HARM if distress else SELF_HARM_CHECK
        return {"category": category, "matched_terms": hyperbole + distress}
    return None


def to_taipei_time(value: Any) -> datetime | None:
    """Convert a Unix timestamp from the database to Taiwan time for display."""
    if value is None:
        return None
    return datetime.fromtimestamp(int(value), TAIPEI)


def crisis_reply(category: str) -> str:
    return CRISIS_REPLIES.get(category, CRISIS_REPLIES[AI_FLAGGED])


def _ensure_table() -> None:
    # Existing databases were created before this table existed; create it on demand.
    global _TABLE_READY
    if _TABLE_READY:
        return
    execute(
        """
        CREATE TABLE IF NOT EXISTS safety_alerts (
            id BIGINT AUTO_INCREMENT PRIMARY KEY,
            child_id VARCHAR(64) NOT NULL,
            source_type VARCHAR(32) NOT NULL,
            category VARCHAR(32) NOT NULL,
            matched_terms JSON NULL,
            excerpt TEXT NOT NULL,
            status VARCHAR(16) NOT NULL DEFAULT 'open',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            resolved_at TIMESTAMP NULL,
            INDEX idx_safety_alerts_status_created (status, created_at)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """
    )
    _TABLE_READY = True


def record_alert(child_id: str, source_type: str, category: str, text: str, matched_terms: list[str]) -> None:
    """Store an alert for counselors. The text is copied so deleting a diary keeps the alert."""
    _ensure_table()
    execute(
        """
        INSERT INTO safety_alerts (child_id, source_type, category, matched_terms, excerpt)
        VALUES (%s, %s, %s, %s, %s)
        """,
        (child_id, source_type, category, json.dumps(matched_terms, ensure_ascii=False), text[:2000]),
    )


def list_alerts(status: str = "open", limit: int = 100) -> list[dict[str, Any]]:
    _ensure_table()
    return fetch_all(
        """
        SELECT a.id, a.child_id, c.name AS child_name, a.source_type, a.category,
               a.matched_terms, a.excerpt, a.status,
               UNIX_TIMESTAMP(a.created_at) AS created_ts,
               UNIX_TIMESTAMP(a.resolved_at) AS resolved_ts
        FROM safety_alerts a
        LEFT JOIN children c ON c.child_id = a.child_id
        WHERE a.status = %s
        ORDER BY a.created_at DESC, a.id DESC
        LIMIT %s
        """,
        (status, limit),
    )


def count_open_alerts() -> int:
    _ensure_table()
    rows = fetch_all("SELECT COUNT(*) AS n FROM safety_alerts WHERE status = 'open'")
    return int(rows[0]["n"]) if rows else 0


def resolve_alert(alert_id: int) -> None:
    _ensure_table()
    execute(
        "UPDATE safety_alerts SET status = 'resolved', resolved_at = CURRENT_TIMESTAMP WHERE id = %s",
        (alert_id,),
    )
