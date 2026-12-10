"""Strength sprouts: a child says they want to act on a strength but has not yet.

Sprouts are kept apart from child_strengths on purpose. They earn no tokens and
never count toward strength scores, ranks or growth; children only get verbal
praise. Teachers see them on the growth dashboard, with a sprout marked as done
once the same strength is later recorded as demonstrated.
"""

from typing import Any

from database.db_connection import execute, fetch_all
from services.safety_service import to_taipei_time

_TABLE_READY = False


def _ensure_table() -> None:
    global _TABLE_READY
    if _TABLE_READY:
        return
    execute(
        """
        CREATE TABLE IF NOT EXISTS strength_sprouts (
            id BIGINT AUTO_INCREMENT PRIMARY KEY,
            child_id VARCHAR(64) NOT NULL,
            strength_name VARCHAR(32) NOT NULL,
            source VARCHAR(32) NOT NULL,
            quote TEXT NOT NULL,
            message TEXT NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            INDEX idx_strength_sprouts_child (child_id, created_at)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """
    )
    _TABLE_READY = True


def record_sprouts(child_id: str, source: str, message: str, sprouts: list[dict[str, Any]]) -> None:
    if not sprouts:
        return
    _ensure_table()
    for sprout in sprouts:
        execute(
            """
            INSERT INTO strength_sprouts (child_id, strength_name, source, quote, message)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (
                child_id,
                sprout["strength_name"],
                source,
                str(sprout.get("evidence_text") or message)[:500],
                message[:2000],
            ),
        )


def list_sprouts(child_id: str) -> list[dict[str, Any]]:
    """Sprouts newest first, each with when (if ever) that strength was later demonstrated."""
    _ensure_table()
    rows = fetch_all(
        """
        SELECT sp.id, sp.strength_name, sp.source, sp.quote,
               UNIX_TIMESTAMP(sp.created_at) AS created_ts,
               (
                   SELECT UNIX_TIMESTAMP(MIN(cs.created_at))
                   FROM child_strengths cs
                   JOIN strengths s ON s.strength_id = cs.strength_id
                   WHERE cs.child_id = sp.child_id
                     AND s.name_zh = sp.strength_name
                     AND cs.created_at >= sp.created_at
               ) AS done_ts
        FROM strength_sprouts sp
        WHERE sp.child_id = %s
        ORDER BY sp.created_at DESC, sp.id DESC
        """,
        (child_id,),
    )
    for row in rows:
        row["created_at_tw"] = to_taipei_time(row.get("created_ts"))
        row["done_at_tw"] = to_taipei_time(row.get("done_ts"))
    return rows


def sprout_counts(child_id: str) -> dict[str, int]:
    _ensure_table()
    rows = fetch_all(
        "SELECT strength_name, COUNT(*) AS n FROM strength_sprouts WHERE child_id = %s GROUP BY strength_name",
        (child_id,),
    )
    return {row["strength_name"]: int(row["n"]) for row in rows}
