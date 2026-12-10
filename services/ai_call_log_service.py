"""Real Gemini usage per call, for comparing the baseline and RAG modes."""

import json
from typing import Any

from database.db_connection import execute, fetch_all

_TABLE_READY = False


def _ensure_table() -> None:
    global _TABLE_READY
    if _TABLE_READY:
        return
    execute(
        """
        CREATE TABLE IF NOT EXISTS ai_call_logs (
            id BIGINT AUTO_INCREMENT PRIMARY KEY,
            child_id VARCHAR(64) NOT NULL,
            feature VARCHAR(32) NOT NULL,
            ai_mode VARCHAR(16) NOT NULL,
            model VARCHAR(64) NULL,
            prompt_tokens INT NOT NULL DEFAULT 0,
            output_tokens INT NOT NULL DEFAULT 0,
            cached_tokens INT NOT NULL DEFAULT 0,
            total_tokens INT NOT NULL DEFAULT 0,
            retrieval_ms INT NOT NULL DEFAULT 0,
            llm_ms INT NOT NULL DEFAULT 0,
            detected_strengths JSON NULL,
            rag_candidates JSON NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            INDEX idx_ai_call_logs_mode_created (ai_mode, created_at)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
        """
    )
    _TABLE_READY = True


def record_ai_call(child_id: str, feature: str, result: dict[str, Any]) -> None:
    usage = result.get("usage") or {}
    if not usage:
        return
    _ensure_table()
    detected = [item.get("strength_name") for item in result.get("detected_strengths", [])]
    candidates = [item.get("strength_name") for item in (result.get("rag") or {}).get("candidates", [])]
    execute(
        """
        INSERT INTO ai_call_logs (child_id, feature, ai_mode, model, prompt_tokens, output_tokens,
            cached_tokens, total_tokens, retrieval_ms, llm_ms, detected_strengths, rag_candidates)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            child_id,
            feature,
            result.get("ai_mode", "baseline"),
            result.get("model", ""),
            usage.get("prompt_tokens", 0),
            usage.get("output_tokens", 0),
            usage.get("cached_tokens", 0),
            usage.get("total_tokens", 0),
            usage.get("retrieval_ms", 0),
            usage.get("llm_ms", 0),
            json.dumps(detected, ensure_ascii=False),
            json.dumps(candidates, ensure_ascii=False),
        ),
    )


def usage_summary() -> list[dict[str, Any]]:
    _ensure_table()
    return fetch_all(
        """
        SELECT ai_mode, COUNT(*) AS calls,
               ROUND(AVG(prompt_tokens)) AS avg_prompt_tokens,
               ROUND(AVG(output_tokens)) AS avg_output_tokens,
               ROUND(AVG(cached_tokens)) AS avg_cached_tokens,
               ROUND(AVG(retrieval_ms + llm_ms)) AS avg_ms
        FROM ai_call_logs
        GROUP BY ai_mode
        ORDER BY ai_mode
        """
    )
