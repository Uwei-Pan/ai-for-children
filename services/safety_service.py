"""Crisis detection and counselor alerts.

Detection here is deliberately rule-based and runs before any AI call, so a
child's safety message is never left to the model alone and still works when
Gemini is missing or failing. False positives are acceptable: a counselor
reviews every alert.
"""

import json
import re
from typing import Any

from database.db_connection import execute, fetch_all


SELF_HARM = "self_harm"
ABUSE = "abuse"
BULLYING = "bullying"
AI_FLAGGED = "ai_flagged"

CATEGORY_LABELS = {
    SELF_HARM: "自傷 / 輕生",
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

_TABLE_READY = False


def detect_crisis(text: str) -> dict[str, Any] | None:
    """Return {"category", "matched_terms"} for the most serious match, or None."""
    compact = re.sub(r"\s+", "", text or "")
    if not compact:
        return None
    for category, terms in CRISIS_TERMS.items():
        matched = [term for term in terms if term in compact]
        if matched:
            return {"category": category, "matched_terms": matched}
    return None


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
               a.matched_terms, a.excerpt, a.status, a.created_at, a.resolved_at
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
