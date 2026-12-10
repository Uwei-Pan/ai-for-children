"""Shared helpers for the RAG build and evaluation scripts."""

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from services.ai_service import get_gemini_api_key, get_gemini_model  # noqa: E402
from services.rag_service import RAG_DATA_DIR  # noqa: E402

RAG_SEED_DIR = PROJECT_ROOT / "data" / "rag"
PROFILES_PATH = PROJECT_ROOT / "data" / "student_strength_profiles.json"


def require_api_key() -> str:
    key = get_gemini_api_key()
    if not key:
        raise SystemExit("沒有設定 GEMINI_API_KEY。")
    return key


def gemini_json(prompt: str, *, max_output_tokens: int = 8000, retries: int = 4) -> Any:
    """One JSON-mode Gemini call with simple backoff on rate limits."""
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=require_api_key())
    config = types.GenerateContentConfig(
        temperature=0.2,
        max_output_tokens=max_output_tokens,
        response_mime_type="application/json",
        thinking_config=types.ThinkingConfig(thinking_level="minimal"),
    )
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        try:
            response = client.models.generate_content(model=get_gemini_model(), contents=prompt, config=config)
            return json.loads(response.text)
        except Exception as exc:  # rate limits, truncated JSON
            last_error = exc
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"Gemini 呼叫失敗：{last_error}")


def parallel_map(func: Callable[[Any], Any], items: list[Any], workers: int = 4) -> list[Any]:
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(func, items))


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
