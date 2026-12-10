"""Teacher feedback on the AI's strength judgments.

Teachers confirm or correct a recorded strength in the teacher view (behind the
counselor password). They may pick several strengths, or 「無」 when the child did
not show one. Rows the teacher marks as safe to share (no names or other
identifying details) can be added to the RAG strength store with
scripts/rag/add_teacher_feedback.py; nothing is sent anywhere until then.

Feedback never changes tokens, scores or charts already recorded.
"""

from __future__ import annotations

import json
from typing import Any

from database.db_connection import execute, fetch_all
from services.safety_service import to_taipei_time

NO_STRENGTH = "無"
_TABLE_READY = False


def _ensure_table() -> None:
    global _TABLE_READY
    if _TABLE_READY:
        return
    execute(
        """
        CREATE TABLE IF NOT EXISTS strength_feedback (
            id BIGINT AUTO_INCREMENT PRIMARY KEY,
            child_strength_id BIGINT NOT NULL,
            child_id VARCHAR(64) NOT NULL,
            evidence_text TEXT NOT NULL,
            ai_label VARCHAR(32) NOT NULL,
            teacher_labels TEXT NOT NULL,
            shareable TINYINT(1) NOT NULL DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE KEY uq_strength_feedback_record (child_strength_id),
            INDEX idx_strength_feedback_child (child_id)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """
    )
    _TABLE_READY = True


def list_recent_detections(child_id: str, limit: int = 15) -> list[dict[str, Any]]:
    """Recent recorded strengths for a child, with any teacher feedback already given."""
    _ensure_table()
    rows = fetch_all(
        """
        SELECT cs.id, cs.evidence_text, cs.source, UNIX_TIMESTAMP(cs.created_at) AS created_ts, s.name_zh AS ai_label,
               f.teacher_labels, f.shareable
        FROM child_strengths cs
        JOIN strengths s ON s.strength_id = cs.strength_id
        LEFT JOIN strength_feedback f ON f.child_strength_id = cs.id
        WHERE cs.child_id = %s
        ORDER BY cs.created_at DESC, cs.id DESC
        LIMIT %s
        """,
        (child_id, limit),
    )
    out = []
    for row in rows:
        labels = json.loads(row["teacher_labels"]) if row.get("teacher_labels") else None
        out.append({
            "id": row["id"],
            "text": row["evidence_text"],
            "source": row["source"],
            "ai_label": row["ai_label"],
            "teacher_labels": labels,
            "shareable": bool(row.get("shareable")),
            "created_at": to_taipei_time(row["created_ts"]),
        })
    return out


def save_feedback(child_id: str, detection: dict[str, Any], teacher_labels: list[str], shareable: bool) -> None:
    labels = [label for label in teacher_labels if label] or [NO_STRENGTH]
    if NO_STRENGTH in labels:
        labels = [NO_STRENGTH]
    _ensure_table()
    execute(
        """
        INSERT INTO strength_feedback (child_strength_id, child_id, evidence_text, ai_label, teacher_labels, shareable)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON DUPLICATE KEY UPDATE teacher_labels = VALUES(teacher_labels), shareable = VALUES(shareable),
                                created_at = CURRENT_TIMESTAMP
        """,
        (detection["id"], child_id, detection["text"], detection["ai_label"],
         json.dumps(labels, ensure_ascii=False), int(shareable)),
    )


def list_shareable_feedback() -> list[dict[str, Any]]:
    """All feedback a teacher marked as safe to add to the strength store."""
    _ensure_table()
    rows = fetch_all(
        "SELECT id, child_id, evidence_text, ai_label, teacher_labels FROM strength_feedback WHERE shareable = 1"
    )
    return [{**row, "teacher_labels": json.loads(row["teacher_labels"])} for row in rows]


def agreement_summary() -> dict[str, Any]:
    """How often teachers agreed with the AI, for the report."""
    _ensure_table()
    rows = fetch_all("SELECT ai_label, teacher_labels FROM strength_feedback")
    total = len(rows)
    agreed = sum(row["ai_label"] in json.loads(row["teacher_labels"]) for row in rows)
    return {"total": total, "agreed": agreed, "rate": agreed / total if total else None}
