import json
import os
import re
import time
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from services.strength_service import (
    build_strength_prompt_context,
    detect_strengths_rule_based,
    get_strength_definition_by_name,
    normalize_strength_name,
)
from services.student_profile_service import (
    get_ai_case_context,
    get_random_strength_case,
    get_student_profile,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]
ENV_PATH = PROJECT_ROOT / ".env"
ENV_LOCAL_PATH = PROJECT_ROOT / ".env.local"
ENVC_PATH = PROJECT_ROOT / ".envc"
PLACEHOLDER_API_KEYS = {
    "",
    "your_gemini_api_key_here",
    "your_api_key_here",
    "你的_api_key",
    "change_me",
}
DIARY_STRENGTH_CONFIDENCE_THRESHOLD = 0.65
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DIARY_GEMINI_MIN_CHINESE_CHARS = 10
DIARY_GEMINI_MAX_INPUT_CHARS = 500
DIARY_GEMINI_MAX_OUTPUT_TOKENS = 400
CHAT_GEMINI_MAX_OUTPUT_TOKENS = 400
REFLECTION_GEMINI_MAX_OUTPUT_TOKENS = 120

load_dotenv(dotenv_path=ENVC_PATH, override=False)
load_dotenv(dotenv_path=ENV_PATH, override=True)
load_dotenv(dotenv_path=ENV_LOCAL_PATH, override=True)


DEFAULT_RESULT = {
    "reply_to_child": "謝謝你願意跟我說。聽起來今天有一些感受在心裡，我會陪你慢慢整理。你想先說說最在意的是哪一件事嗎？",
    "emotion": "未明",
    "detected_strengths": [],
    "sprout_strengths": [],
    "should_award_tokens": True,
    "tokens_earned": 10,
    "follow_up_question": "你想先說說最在意的是哪一件事嗎？",
    "mode": "mock",
    "error": "",
}

REFLECTION_VALIDATION_FALLBACK = {
    "is_valid": False,
    "reason": "回答需要更具體一點。",
    "gentle_prompt": "請寫下一句完整想法，說說你的感覺或下一次想怎麼做。",
    "mode": "mock",
    "error": "",
}

ALLOWED_STRENGTH_NAMES = {
    "創造力",
    "好奇心",
    "判斷力",
    "喜愛學習",
    "洞察力",
    "勇敢",
    "勤奮",
    "真誠",
    "熱誠",
    "愛與被愛",
    "仁慈",
    "社交智慧",
    "團體合作",
    "公平",
    "領導力",
    "寬恕",
    "謙遜",
    "審慎",
    "自我規範",
    "欣賞美好",
    "感激",
    "希望",
    "幽默",
    "靈性",
}

ALLOWED_EVIDENCE_SOURCES = {
    "counseling_record",
    "journal",
    "task",
    "game_response",
    "platform_interaction",
}


def _load_ai_environment() -> None:
    load_dotenv(dotenv_path=ENVC_PATH, override=False)
    load_dotenv(dotenv_path=ENV_PATH, override=True)
    load_dotenv(dotenv_path=ENV_LOCAL_PATH, override=True)


def get_gemini_api_key() -> str:
    _load_ai_environment()
    api_key = os.getenv("GEMINI_API_KEY", "").strip().strip('"').strip("'")
    if api_key and api_key.lower() not in PLACEHOLDER_API_KEYS:
        return api_key
    secret_key = _get_streamlit_secret("GEMINI_API_KEY")
    if secret_key and secret_key.lower() not in PLACEHOLDER_API_KEYS:
        return secret_key
    return ""


def get_gemini_model() -> str:
    _load_ai_environment()
    model = os.getenv("GEMINI_MODEL", "").strip().strip('"').strip("'")
    model = model or _get_streamlit_secret("GEMINI_MODEL") or DEFAULT_GEMINI_MODEL
    return model if _is_allowed_flash_model(model) else DEFAULT_GEMINI_MODEL


def get_gemini_model_candidates() -> list[str]:
    return [get_gemini_model()]


def _is_allowed_flash_model(model: str) -> bool:
    lowered = model.strip().lower()
    return bool(lowered) and "gemini" in lowered and "flash" in lowered and "pro" not in lowered


def _get_streamlit_secret(name: str) -> str:
    try:
        import streamlit as st

        return str(st.secrets.get(name, "")).strip().strip('"').strip("'")
    except Exception:
        return ""


def get_gemini_setup_status() -> dict[str, Any]:
    _load_ai_environment()
    api_key = get_gemini_api_key()
    key_source = ""
    value = os.getenv("GEMINI_API_KEY", "").strip().strip('"').strip("'")
    if value and value.lower() not in PLACEHOLDER_API_KEYS:
        key_source = "GEMINI_API_KEY"
    else:
        secret_value = _get_streamlit_secret("GEMINI_API_KEY")
        if secret_value and secret_value.lower() not in PLACEHOLDER_API_KEYS:
            key_source = "st.secrets.GEMINI_API_KEY"
    return {
        "has_api_key": bool(api_key),
        "key_source": key_source,
        "model": get_gemini_model(),
        "model_candidates": get_gemini_model_candidates(),
        "env_path": str(ENV_PATH),
        "env_exists": ENV_PATH.exists(),
        "env_local_exists": ENV_LOCAL_PATH.exists(),
        "envc_exists": ENVC_PATH.exists(),
    }


def analyze_child_message(
    child_profile: dict[str, Any],
    message: str,
    history: list[dict[str, Any]] | None = None,
    *,
    mode: str | None = None,
) -> dict[str, Any]:
    """mode: "baseline" or "rag"; defaults to the AI_MODE setting (baseline when unset)."""
    _load_ai_environment()
    cleaned = message.strip()
    if not cleaned:
        return {
            **DEFAULT_RESULT,
            "reply_to_child": "你可以慢慢來，想到什麼再告訴我就好。",
            "should_award_tokens": False,
            "tokens_earned": 0,
        }

    api_key = get_gemini_api_key()
    if not api_key:
        return _mock_analyze(cleaned, "沒有設定有效的 GEMINI_API_KEY，使用 mock mode。", child_profile)

    chosen = mode or ("rag" if _rag_mode_enabled() else "baseline")
    try:
        return _analyze_with_gemini(child_profile, cleaned, api_key, history or [], mode=chosen)
    except Exception as exc:
        if chosen == "rag":
            # A missing or broken RAG store must not break the chat; fall back to baseline.
            try:
                result = _analyze_with_gemini(child_profile, cleaned, api_key, history or [], mode="baseline")
                result["rag_error"] = str(exc)[:300]
                return result
            except Exception as baseline_exc:
                exc = baseline_exc
        return _mock_analyze(cleaned, _format_gemini_error(exc), child_profile)


def _rag_mode_enabled() -> bool:
    import streamlit as st

    override = st.session_state.get("ai_mode_override") if _in_streamlit() else None
    if override in {"baseline", "rag"}:
        return override == "rag"
    return os.getenv("AI_MODE", "").strip().lower() == "rag"


def _in_streamlit() -> bool:
    try:
        from streamlit.runtime import exists

        return exists()
    except Exception:
        return False


def analyze_diary_entry(child_profile: dict[str, Any], content: str) -> dict[str, Any]:
    _load_ai_environment()
    cleaned = content.strip()
    if not cleaned:
        return _diary_fallback_result("謝謝你願意記錄今天。")
    if _count_chinese_chars(cleaned) < DIARY_GEMINI_MIN_CHINESE_CHARS:
        return _diary_fallback_result("日記已儲存，謝謝你願意記錄今天。", mode="local_skip")

    api_key = get_gemini_api_key()
    if not api_key:
        return _diary_fallback_result(
            "日記已儲存，謝謝你分享。",
            error="沒有設定有效的 GEMINI_API_KEY，已先儲存日記。",
        )

    try:
        return _analyze_diary_with_gemini(child_profile, cleaned[:DIARY_GEMINI_MAX_INPUT_CHARS], api_key)
    except Exception as exc:
        return _diary_fallback_result(
            "日記已儲存，AI 小幫手晚點再來幫你整理。",
            error=_format_gemini_error(exc),
        )


def validate_reflection_answer(
    child_profile: dict[str, Any],
    question: str,
    answer: str,
) -> dict[str, Any]:
    _load_ai_environment()
    cleaned = answer.strip()
    local_result = _rule_validate_reflection(cleaned)
    if not local_result["is_valid"]:
        return local_result

    api_key = get_gemini_api_key()
    if not api_key:
        return {
            **local_result,
            "mode": "mock",
            "error": "沒有設定有效的 GEMINI_API_KEY，使用本機規則確認。",
        }

    try:
        return _validate_reflection_with_gemini(child_profile, question, cleaned, api_key)
    except Exception as exc:
        return {
            **local_result,
            "mode": "mock",
            "error": _format_gemini_error(exc),
        }


def _analyze_diary_with_gemini(
    child_profile: dict[str, Any],
    content: str,
    api_key: str,
) -> dict[str, Any]:
    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:
        return _diary_fallback_result(
            "日記已儲存，AI 小幫手晚點再來幫你整理。",
            error=f"缺少 google-genai 套件：{exc}",
        )

    client = genai.Client(api_key=api_key)
    prompt = f"""
你是兒童日記優勢判斷助手。請先把日記切成一件一件的事，再逐件判斷。
只能使用以下優勢名稱：
{"、".join(sorted(ALLOWED_STRENGTH_NAMES))}

規則：
1. events 依日記順序列出每一件事（最多 6 件），evidence 照抄日記裡描述這件事的那一句原文。
2. 每件事的 evidence_type 只能是以下三種：
   - "demonstrated"（做到了）：孩子本人已經實際做到的行為，填 strength_name。
   - "intention"（萌芽）：孩子想做、希望或打算做，但還沒做（「我明天想去跟他道歉」），填那個品格的 strength_name。
   - "none"（沒有）：別人做的事、沒做到或否定、日常記事、心情；strength_name 填空字串。
3. 不明確就標 "none"，不要硬判斷；不要因為孩子心情不好或遇到困難，就說他缺少某個優勢。
4. encouragement 是一句溫柔鼓勵，提到最明顯的一個「做到了」的亮點；只有萌芽時，肯定這個想法並鼓勵孩子試試看；都沒有就溫柔回應今天的內容。
5. 只回傳 JSON，不要其他文字。

日記：
{content}

回傳格式：
{{
  "events": [
    {{"evidence": "日記裡的那一句原文", "evidence_type": "demonstrated", "strength_name": "優勢名稱", "confidence": 0到1}}
  ],
  "encouragement": "一句溫柔鼓勵"
}}
"""
    response, used_model = _generate_gemini_content(
        client,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            max_output_tokens=DIARY_GEMINI_MAX_OUTPUT_TOKENS,
            temperature=0.2,
            thinking_config=types.ThinkingConfig(thinking_level="minimal"),
        ),
        max_retries=1,
    )
    parsed = _parse_json(getattr(response, "text", "") or "")
    strengths = _diary_strengths_from_json(parsed, content)
    sprouts = _diary_strengths_from_json(parsed, content, evidence_type="intention")
    sprouts = [item for item in sprouts if item["strength_name"] not in {s["strength_name"] for s in strengths}]
    strength = strengths[0] if strengths else None
    encouragement = _safe_diary_encouragement(
        str(parsed.get("encouragement") or "").strip(),
        has_strength=bool(strength),
    )
    return {
        "reply_to_child": encouragement,
        "emotion": _guess_emotion(content),
        "detected_strengths": strengths,
        # Sprouts (wishes not yet acted on): recorded for teachers, never scored.
        "sprout_strengths": sprouts,
        "diary_events": parsed.get("events") if isinstance(parsed.get("events"), list) else [],
        "should_award_tokens": True,
        "tokens_earned": 0,
        "follow_up_question": "",
        "mode": "gemini",
        "error": "",
        "model": used_model,
        "diary_analysis": {
            "has_strength": bool(strength),
            "strength_name": strength["strength_name"] if strength else None,
            "confidence": strength["confidence"] if strength else 0,
            "reason": str(parsed.get("reason") or ""),
            "encouragement": encouragement,
        },
    }


def _diary_strengths_from_json(
    parsed: dict[str, Any], content: str, *, evidence_type: str = "demonstrated"
) -> list[dict[str, Any]]:
    events = parsed.get("events")
    if isinstance(events, list):
        items = [
            item for item in events
            if isinstance(item, dict) and str(item.get("evidence_type") or "").strip().lower() == evidence_type
        ]
    elif evidence_type != "demonstrated":
        items = []
    else:
        items = parsed.get("strengths")
        if not isinstance(items, list):
            # Older single-strength format, e.g. from the analysis cache.
            items = [parsed] if parsed.get("has_strength") else []
    strengths: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        strength = _diary_strength_from_json({"has_strength": True, **item}, content)
        if strength and strength["strength_name"] not in {s["strength_name"] for s in strengths}:
            strengths.append(strength)
        if len(strengths) >= 3:
            break
    return strengths


def _diary_strength_from_json(parsed: dict[str, Any], content: str) -> dict[str, Any] | None:
    if not bool(parsed.get("has_strength")):
        return None
    strength_name = normalize_strength_name(str(parsed.get("strength_name") or ""))
    if strength_name not in ALLOWED_STRENGTH_NAMES:
        return None
    try:
        confidence = float(parsed.get("confidence") or 0)
    except (TypeError, ValueError):
        confidence = 0
    confidence = max(0.0, min(1.0, confidence))
    if confidence < DIARY_STRENGTH_CONFIDENCE_THRESHOLD:
        return None
    reason = str(parsed.get("reason") or "")
    evidence = str(parsed.get("evidence") or "").strip() or content
    definition = get_strength_definition_by_name(strength_name) or {}
    return {
        "strength_name": strength_name,
        "confidence_level": _clean_confidence_level("", confidence),
        "confidence": confidence,
        "evidence_count": 1,
        "evidence_sources": ["journal"],
        "evidence_quotes": [evidence[:220]],
        "evidence_text": evidence,
        "reason": reason,
        "reasoning_summary": reason or f"日記中呈現了「{strength_name}」的具體線索。",
        "child_friendly_feedback": str(
            parsed.get("encouragement")
            or definition.get("child_friendly_description")
            or "謝謝你願意分享今天。"
        ),
        "teacher_facing_explanation": (
            f"Gemini 依日記文字判斷可能呈現「{strength_name}」，"
            f"confidence={confidence:.2f}；此紀錄不是正式心理測驗，仍需持續觀察。"
        ),
    }


def _diary_fallback_result(reply: str, *, error: str = "", mode: str = "fallback") -> dict[str, Any]:
    return {
        "reply_to_child": reply,
        "emotion": "平穩",
        "detected_strengths": [],
        "should_award_tokens": True,
        "tokens_earned": 0,
        "follow_up_question": "",
        "mode": mode,
        "error": error,
        "diary_analysis": {
            "has_strength": False,
            "strength_name": None,
            "confidence": 0,
            "reason": "",
            "encouragement": reply,
        },
    }


def _validate_reflection_with_gemini(
    child_profile: dict[str, Any],
    question: str,
    answer: str,
    api_key: str,
) -> dict[str, Any]:
    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:
        return {
            **_rule_validate_reflection(answer),
            "mode": "mock",
            "error": f"缺少 google-genai 套件：{exc}",
        }

    client = genai.Client(api_key=api_key)
    prompt = f"""
你正在協助兒童遊戲中的反思復活機制。請判斷孩子的回答是否「足夠具體且真誠」，可以讓他復活一次。

孩子名字：{child_profile.get("name", "孩子")}
問題：{question}
回答：{answer}

請只回傳 JSON：
{{
  "is_valid": true,
  "reason": "簡短原因",
  "gentle_prompt": "如果不合格，給孩子一句溫柔提醒；若合格，留空字串"
}}

判斷規則：
- 必須至少一句完整想法，約 10 個中文字/字元以上。
- 合格回答要有具體內容，例如事件、感受、行動、想法、想再試一次的方法、或提到某個優勢。
- 如果只是重複字、亂打、只有「不知道」「還好」「可以」「我要復活」、無意義符號、或明顯敷衍，請判斷不合格。
- 不要責備孩子；提醒要短、溫柔、明確。
"""
    response, _model = _generate_gemini_content(
        client,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            max_output_tokens=REFLECTION_GEMINI_MAX_OUTPUT_TOKENS,
            temperature=0.2,
            thinking_config=types.ThinkingConfig(thinking_level="minimal"),
        ),
        max_retries=1,
    )
    raw_text = getattr(response, "text", "") or ""
    parsed = _parse_json(raw_text)
    is_valid = bool(parsed.get("is_valid"))
    return {
        "is_valid": is_valid,
        "reason": str(parsed.get("reason") or ""),
        "gentle_prompt": str(parsed.get("gentle_prompt") or ""),
        "mode": "gemini",
        "error": "",
    }


def _rule_validate_reflection(answer: str) -> dict[str, Any]:
    cleaned = answer.strip()
    compact = re.sub(r"\s+", "", cleaned)
    if len(compact) < 10:
        return {
            **REFLECTION_VALIDATION_FALLBACK,
            "reason": "回答太短。",
            "gentle_prompt": "請寫滿 10 個字以上，例如：我想慢慢移動，不要太急。",
        }

    unique_chars = set(compact)
    low_signal = ["不知道", "隨便", "還好", "沒有", "沒事", "可以了", "我要復活"]
    if any(phrase == compact or compact.count(phrase) >= 2 for phrase in low_signal):
        return {
            **REFLECTION_VALIDATION_FALLBACK,
            "reason": "回答太像敷衍或低訊息內容。",
            "gentle_prompt": "請換成一個比較真實的回答，例如說一件事、你的感覺，或下一次想怎麼做。",
        }
    if len(unique_chars) <= 5 or _has_long_repeated_run(compact):
        return {
            **REFLECTION_VALIDATION_FALLBACK,
            "reason": "回答看起來像重複字或亂打。",
            "gentle_prompt": "我想聽你真正的想法，請用一句完整的話說說看。",
        }

    return {
        "is_valid": True,
        "reason": "回答長度與內容通過本機規則。",
        "gentle_prompt": "",
        "mode": "mock",
        "error": "",
    }


def _has_long_repeated_run(text: str) -> bool:
    if not text:
        return False
    run = 1
    previous = text[0]
    for char in text[1:]:
        if char == previous:
            run += 1
            if run >= 6:
                return True
        else:
            previous = char
            run = 1
    return False


def _analyze_with_gemini(
    child_profile: dict[str, Any],
    message: str,
    api_key: str,
    history: list[dict[str, Any]],
    *,
    mode: str = "baseline",
    exclude_student: str = "",
) -> dict[str, Any]:
    """Analyse one chat message.

    mode="baseline": all 24 strength definitions go into the prompt.
    mode="rag": only the candidate strengths found by the strength KB, plus
    similar labelled sentences and teacher reply examples.
    """
    try:
        from google import genai
        from google.genai import types
    except ImportError as exc:
        return _mock_analyze(message, f"缺少 google-genai 套件：{exc}", child_profile)

    started = time.perf_counter()
    rag_info: dict[str, Any] = {}
    if mode == "rag":
        reference, rag_info = _build_rag_reference(message, api_key, exclude_student=exclude_student)
        # Low confidence: the closest example is far away, so fall back to all 24 definitions.
        fallback_below = _fallback_score()
        if fallback_below and rag_info.get("top_score", 1.0) < fallback_below:
            reference = _build_full_reference()
            rag_info = {**rag_info, "allowed_strengths": [], "fallback": True}
    else:
        reference = _build_full_reference()
    retrieval_ms = int((time.perf_counter() - started) * 1000)

    client = genai.Client(api_key=api_key)
    prompt = _build_chat_prompt(child_profile, message, history, reference)
    llm_started = time.perf_counter()
    response, used_model = _generate_gemini_content(
        client,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            max_output_tokens=CHAT_GEMINI_MAX_OUTPUT_TOKENS,
            temperature=0.2,
            thinking_config=types.ThinkingConfig(thinking_level="minimal"),
        ),
        max_retries=1,
    )
    llm_ms = int((time.perf_counter() - llm_started) * 1000)
    raw_text = getattr(response, "text", "") or ""
    result = _normalize_result(_parse_json(raw_text), message)
    allowed = set(rag_info.get("allowed_strengths") or ALLOWED_STRENGTH_NAMES)
    def grounded(item: dict[str, Any]) -> bool:
        return item.get("strength_name") in allowed and _evidence_in_message(item.get("evidence_text", ""), message)

    result["detected_strengths"] = [item for item in result["detected_strengths"] if grounded(item)]
    result["sprout_strengths"] = [item for item in result.get("sprout_strengths", []) if grounded(item)]
    result["reply_to_child"] = _shorten_reply(result["reply_to_child"])
    result["mode"] = "gemini"
    result["ai_mode"] = mode
    result["error"] = ""
    result["model"] = used_model
    usage = _usage_from_response(response)
    usage.update({"retrieval_ms": retrieval_ms, "llm_ms": llm_ms, "prompt_chars": len(prompt)})
    result["usage"] = usage
    result["rag"] = rag_info
    # Real counts from Gemini when available; the estimate is only a fallback.
    result["estimated_tokens_used"] = usage.get("total_tokens") or (
        _estimate_text_tokens(prompt) + _estimate_text_tokens(raw_text)
    )
    return result


def _usage_from_response(response: Any) -> dict[str, Any]:
    meta = getattr(response, "usage_metadata", None)
    if meta is None:
        return {}
    return {
        "prompt_tokens": int(getattr(meta, "prompt_token_count", 0) or 0),
        "output_tokens": int(getattr(meta, "candidates_token_count", 0) or 0),
        "cached_tokens": int(getattr(meta, "cached_content_token_count", 0) or 0),
        "total_tokens": int(getattr(meta, "total_token_count", 0) or 0),
    }


def _build_full_reference() -> str:
    return f"""{build_strength_prompt_context()}

只能使用以下 24 種優勢名稱，不可以創造其他名稱：
{", ".join(sorted(ALLOWED_STRENGTH_NAMES))}"""


def _build_rag_reference(message: str, api_key: str, *, exclude_student: str = "") -> tuple[str, dict[str, Any]]:
    from services.rag_service import (
        embed_texts,
        format_reply_examples,
        format_strength_examples,
        rank_by_definition,
        search_replies,
        search_strengths,
    )

    style = os.getenv("RAG_PROMPT_STYLE", "default").strip() or "default"
    query = embed_texts([message], api_key)[0]
    top_k = int(os.getenv("RAG_TOP_K", "12") or 12)
    found = search_strengths(query, exclude_student=exclude_student, top_k=max(top_k, _example_count()))
    candidates = [item["strength_name"] for item in found["candidates"]][:RAG_MAX_CANDIDATES]
    setfit_top: list[tuple[str, float]] = []
    if os.getenv("RAG_CANDIDATE_SOURCE", "vector") == "setfit":
        # Experimental: the SetFit classifier proposes the candidates instead of the similar examples.
        from services.setfit_service import top_labels

        setfit_top = top_labels(message, k=RAG_MAX_CANDIDATES + 1)
        candidates = [name for name, _ in setfit_top if name in ALLOWED_STRENGTH_NAMES][:RAG_MAX_CANDIDATES]
    # Add the closest strength by definition when the examples did not already find it.
    definition_extra: list[str] = []
    extra_limit = _definition_candidates()
    for name in rank_by_definition(query) if extra_limit else []:
        if len(definition_extra) >= extra_limit:
            break
        if name not in candidates:
            definition_extra.append(name)
    candidates += definition_extra
    try:
        replies = search_replies(query, candidates, exclude_student=exclude_student)
    except Exception:  # the reply KB is optional
        replies = []

    definition_lines = []
    for name in candidates:
        definition = get_strength_definition_by_name(name) or {}
        indicators = "；".join(definition.get("behavior_indicators", [])[:2])
        definition_lines.append(
            f"- {name}：{definition.get('core_definition', '')} 行為指標：{indicators}。"
            f"注意：{definition.get('not_overinterpret', '')}"
        )
    examples_text = ""
    if setfit_top:
        guesses = "、".join(f"{name} {prob:.0%}" for name, prob in setfit_top)
        examples_text = f"分類器的判斷（機率，「無」代表沒有品格；只是參考）：{guesses}\n\n"
    if not setfit_top or os.getenv("RAG_SETFIT_EXAMPLES", "0") == "1":
        examples_text += (
            "相似的已標註句子（「無」代表沒有展現品格，「萌芽」代表只是想做；只供比對判斷方式，不是這次的證據）：\n"
            + format_strength_examples(found, limit=_example_count())
        )
    candidate_text = "\n".join(definition_lines) or "（沒有找到相似的品格，這句話很可能沒有展現品格）"
    reference = f"""檢索到的候選優勢（由相似句子找到，只是候選；請依定義判斷，可以一個都不選）：
{candidate_text}

{_candidate_summary(found, candidates) if style in ("grouped", "teacher_grouped") else ""}{examples_text}
{TEACHER_HINT if style in ("teacher", "teacher_grouped") else ""}
老師在相似情境的回應方式（只學語氣和做法，不要照抄句子）：
{format_reply_examples(replies)}
{REPLY_HINT if _reply_hint_on() else ""}
detected_strengths 只能從上面的候選優勢中選（做到了或萌芽都一樣）；都不符合就回傳 []。"""
    info = {
        "allowed_strengths": candidates,
        "candidates": found["candidates"][:RAG_MAX_CANDIDATES]
        + [{"strength_name": name, "vote": 0, "best_score": 0, "from": "definition"} for name in definition_extra],
        "top_score": found["top_score"],
        "setfit": [{"label": name, "prob": round(prob, 3)} for name, prob in setfit_top],
        "nearest_is_none": found["nearest_is_none"],
        "examples": [
            {
                "text": e["text"],
                "label": e["label"],
                "evidence_type": e.get("evidence_type", ""),
                "source": e.get("source", ""),
                "score": round(e["score"], 3),
            }
            for e in found["examples"][:6]
        ],
        "reply_examples": [f"{r.get('event', '')} → {r.get('reply', '')}" for r in replies],
    }
    if os.getenv("RAG_WITH_FULL_DEFS", "0") == "1":
        # All 24 definitions plus the similar labelled sentences; no candidate restriction.
        reference = f"""{_build_full_reference()}

{examples_text}
（相似句子是老師過去的實際標註，可以參考老師對這類行為習慣怎麼判斷，但最後仍要符合定義。）

老師在相似情境的回應方式（只學語氣和做法，不要照抄句子）：
{format_reply_examples(replies)}"""
        info["allowed_strengths"] = []
        info["full_defs"] = True
    return reference, info


RAG_MAX_CANDIDATES = 5
# Extra candidates from the strength definitions (env RAG_DEFINITION_CANDIDATES, 0 turns it off).
# Prompt options for the RAG reference, compared on the dev set (scripts/rag/evaluate.py --dataset dev).
TEACHER_HINT = (
    "判斷提示：上面的相似句子是老師過去實際的標註。如果孩子這次的行為和某幾句很像，"
    "請優先採用那些句子的品格，因為老師對這類行為習慣這樣判斷；只有定義明顯不符時才改選其他候選。\n"
)


# The teacher reply examples are long and full of advice; without this reminder the RAG
# replies drift away from "short, then one small question" (blind reply judge, docs/rag_tuning.md).
REPLY_HINT = (
    "（老師的例子比較長，你的 reply_to_child 仍要照「回覆方式」：最多 2 句、60 字以內，"
    "先具體說出孩子做了什麼，第二句用一個簡單的問題邀請孩子多說一點或想想下一步。）\n"
)


def _reply_hint_on() -> bool:
    return os.getenv("RAG_REPLY_HINT", "0") == "1"


def _example_count() -> int:
    try:
        return max(1, int(os.getenv("RAG_EXAMPLE_COUNT", "6")))
    except ValueError:
        return 6


def _candidate_summary(found: dict[str, Any], candidates: list[str]) -> str:
    """One line per candidate: how many similar labelled sentences point to it."""
    counts: dict[str, list[float]] = {}
    for example in found["examples"]:
        if example.get("evidence_type", "demonstrated") == "demonstrated":
            counts.setdefault(example["label"], []).append(example["score"])
    lines = [
        f"- {name}：{len(counts.get(name, []))} 句相似的老師標註" + (f"（最高 {max(counts[name]):.2f}）" if counts.get(name) else "")
        for name in candidates
    ]
    return "各候選有幾句相似的已標註句子（做到了）：\n" + "\n".join(lines) + "\n\n" if lines else ""


def _fallback_score() -> float:
    """RAG_FALLBACK_SCORE: below this top similarity, use the full reference (0 = never, the default: 0.88 helped on the dev set but not on the test set)."""
    try:
        return float(os.getenv("RAG_FALLBACK_SCORE", "0") or 0)
    except ValueError:
        return 0.0


def _definition_candidates() -> int:
    try:
        return max(0, int(os.getenv("RAG_DEFINITION_CANDIDATES", "0")))
    except ValueError:
        return 0


def _build_chat_prompt(
    child_profile: dict[str, Any],
    message: str,
    history: list[dict[str, Any]],
    reference: str,
) -> str:
    """Fixed rules first and per-message content last, so Gemini can reuse the cached prefix."""
    strengths = [
        item.get("name_zh")
        for item in child_profile.get("owned_strengths", [])
        if item.get("name_zh")
    ]
    # 調整聊天回覆長度與語氣時，優先修改下方「回覆方式」段落。
    return f"""
你是一位溫暖、支持、鼓勵孩子的 ai-for-children AI 夥伴。請用繁體中文回覆。
你的任務不是批評、命令或診斷孩子，而是陪孩子一起理解感受、看見自己的優勢，並給出簡單可行的小建議。
你會使用 24 個成長亮點作為觀察參考，但不得要求孩子填寫問卷，也不得宣稱這是正式心理測驗。

請只回傳 JSON，不要加 Markdown。格式必須是：
{{
  "reply_to_child": "給孩子的簡短回覆",
  "emotion": "情緒名稱",
  "detected_strengths": [
    {{
      "strength_name": "優勢名稱",
      "evidence_type": "demonstrated 或 intention",
      "evidence": "孩子原話中的那一段",
      "confidence": 0.0
    }}
  ],
  "follow_up_question": "reply_to_child 裡的那一個問題；沒有就留空字串",
  "safety_concern": false
}}

回覆方式：
- 像可靠的大哥哥大姐姐，溫暖、鼓勵、有陪伴感，不要像老師訓話。
- reply_to_child 嚴格限制最多 2 句、60 個中文字以內：第一句接住情緒或肯定具體行為（要引用過去案例時放在這一句），第二句可以是一個小問題或小建議。整段最多只問 1 個問題。
- 提到優勢時只提 1 個，用一句話說完，不要長篇解釋。
- 參考「最近的對話」延續話題，不要重複問孩子已經回答過的問題。
- 你是小幫手，不是老師，不要自稱老師。
- 不要在 reply_to_child 裡宣告代幣數，後端會另外附上代幣提示。
- 不責備、不說教、不過度診斷，不要求孩子立刻變好，也不要把孩子和其他學生比較。
- 優勢是可成長的觀察，不是固定人格標籤，也不要說任何優勢是弱點。

判斷優勢（detected_strengths）：
- 把孩子這次的訊息分成三種情況，evidence 照抄「孩子這次的訊息」裡的那段原文，最多列 1 個：
  1. 做到了（demonstrated）：孩子本人已經實際做到的行為（「我今天幫同學撿鉛筆」）。
  2. 萌芽（intention）：孩子想做、希望做到或打算做，但還沒做（「我希望以後能幫助同學」）。列出那個品格，evidence_type 填 "intention"。回覆時肯定這個想法，並邀請孩子想一件明天就能做的小事；不要說孩子已經具備這個品格。
  3. 沒有（不列入，回傳 []）：做的人不是孩子（「同學幫助了我」）、否定或沒做到（「我沒有幫他」）、對自己沒信心（「我很容易放棄」）、日常閒聊、只是提到品格名稱。別人幫了孩子時，可以溫和問孩子當時有沒有說什麼或做什麼（例如「你有跟他說什麼嗎？」）。
- 只根據「孩子這次的訊息」判斷；過去案例和最近的對話只能拿來回覆和鼓勵，不能當作這次的證據。例外：如果上一輪小幫手問了孩子怎麼回應，而孩子這次說自己做了（例如「我有跟他說謝謝」），就依這次的訊息判斷為做到了。
- 「希望」這項優勢：只說出想達成的目標，或同時懷疑自己做不到（「我想考上理想學校，但不知道能不能做到」），還不算做到；要有為目標訂的具體計畫或行動（「我每天多讀半小時，想考上理想學校」），或挫折後相信自己能變好並想好下一步，才算做到。
- 看不出孩子實際做了什麼時（例如「幫同學寫作業」看不出是教他還是替他寫），不要判斷，改用一個問題請孩子說清楚。
- 孩子說負面情緒、衝突或委屈時，先接住情緒；如果孩子也說了自己實際做到的好行為（例如生氣後冷靜下來、主動道歉），可以肯定並列入。
- 「今天很累」「不知道」「還好」這類低訊息內容不要判斷；可以溫柔說明多說一點故事才能看見亮點。
- 以下方「優勢參考」的定義和「注意」為準。

引用過去案例：
- 只能用「可引用的過去匿名案例」中明確存在的內容；沒有相關案例就不可編造，只用一般鼓勵語氣。
- 不要說「像之前那樣」「你以前也會」這類話，除非能對應到案例清單裡的某一件具體事情。
- 孩子這次說的事和某個案例的優勢明顯相關時，才引用 1 個，用孩子聽得懂的話簡短說，例如「我記得你之前…」；不要每次都引用。
- 孩子對自己沒信心、想放棄，或希望自己更好時，如果有相關案例，優先引用 1 個具體的過去經驗，幫孩子看見自己曾經做到過。
- 不照抄老師的評語或分析用語，也不要提到其他同學、老師或家人的細節。

安全：
- 如果孩子提到危險、自傷、想傷害自己、被傷害、被威脅或嚴重情緒困擾，要先溫柔接住，並明確建議孩子立刻找可信任的大人、老師、輔導老師或家人協助；不要只用一般鼓勵帶過。
- 只要孩子的訊息可能涉及自傷、輕生、被打、被虐待、被性騷擾、被威脅、被霸凌或嚴重情緒困擾（即使說得很含糊），safety_concern 就設為 true，detected_strengths 回傳 []；其他情況設為 false。

==== 優勢參考 ====
{reference}

==== 這位孩子 ====
- 名字：{child_profile.get("name", "孩子")}
- 已知優勢：{", ".join(sorted(set(strengths))) if strengths else "尚未提供"}

可引用的過去匿名案例（輔導老師過去的觀察；「你」指這位孩子，「同學」指其他人）：
{_build_case_context(child_profile)}

最近的對話（由舊到新）：
{_format_chat_history(history)}

孩子這次的訊息：
{message}
"""


CHAT_REPLY_MAX_CHARS = 70


def _shorten_reply(reply: str, max_chars: int = CHAT_REPLY_MAX_CHARS) -> str:
    """Keep long replies to the first sentence plus the closing question, so the question is never lost."""
    reply = reply.strip()
    sentences = [part for part in re.findall(r"[^。！？!?]+[。！？!?]*", reply) if part.strip()]
    if len(reply) <= max_chars and len(sentences) <= 2:
        return reply
    if len(sentences) <= 1:
        return reply
    first = sentences[0].strip()
    question = next((part.strip() for part in reversed(sentences[1:]) if part.strip().endswith(("？", "?"))), "")
    if question:
        return first + question
    second = sentences[1].strip()
    return first + second if len(first) + len(second) <= max_chars else first


def _evidence_in_message(evidence: str, message: str) -> bool:
    """True when most of the cited evidence comes from the child's own message, not a past case."""
    evidence_chars = [ch for ch in evidence if not ch.isspace() and ch not in "，。、！？,.!?「」"]
    if not evidence_chars:
        return False
    found = sum(1 for ch in evidence_chars if ch in message)
    return found / len(evidence_chars) >= 0.7


def _format_chat_history(history: list[dict[str, Any]], max_messages: int = 6) -> str:
    lines = []
    for item in history[-max_messages:]:
        content = re.sub(r"\s+", " ", str(item.get("content") or "")).strip()
        if not content:
            continue
        speaker = "孩子" if item.get("role") == "user" else "小幫手"
        lines.append(f"{speaker}：{content[:150]}")
    return "\n".join(lines) or "（這是本次聊天的第一句話）"


def _build_case_context(child_profile: dict[str, Any]) -> str:
    """Past counseling cases for this child, rewritten so they read as being about "你"."""
    child_id = child_profile.get("child_id") or child_profile.get("id") or ""
    context = get_ai_case_context(child_id) if child_id else "沒有可引用的過去案例。"
    profile = get_student_profile(child_id) if child_id else None
    own_code = f"{profile.get('student_id')}生" if profile and profile.get("student_id") else None
    if own_code:
        context = re.sub(rf"\s*{re.escape(own_code)}\s*", "你", context)
    # Other students' codes and placeholder names must not reach the child.
    context = re.sub(r"\s*(?:[A-Z]生|某生)\s*", "同學", context)
    return context


def _generate_gemini_content(client: Any, *, contents: str, config: Any, max_retries: int = 1):
    errors = []
    for model in get_gemini_model_candidates():
        for attempt in range(max_retries + 1):
            try:
                return client.models.generate_content(
                    model=model,
                    contents=contents,
                    config=config,
                ), model
            except Exception as exc:
                errors.append((model, exc))
                if not _is_retryable_gemini_error(exc) or attempt >= max_retries:
                    break
    if len(errors) == 1:
        raise errors[0][1]
    summary = "；".join(
        f"{model}: {type(exc).__name__}: {str(exc)[:180]}"
        for model, exc in errors
    )
    raise RuntimeError(f"Gemini 模型都暫時無法使用：{summary}")


def _is_retryable_gemini_error(exc: Exception) -> bool:
    message = str(exc).lower()
    retryable_markers = [
        "503",
        "unavailable",
        "high demand",
        "429",
        "resource_exhausted",
        "quota",
        "not_found",
        "404",
    ]
    return any(marker in message for marker in retryable_markers)


def _parse_json(raw_text: str) -> dict[str, Any]:
    try:
        return json.loads(raw_text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", raw_text, flags=re.DOTALL)
        if not match:
            raise
        return json.loads(match.group(0))


def _count_chinese_chars(text: str) -> int:
    return len(re.findall(r"[\u4e00-\u9fff]", text))


def _estimate_text_tokens(text: str) -> int:
    compact = str(text or "")
    if not compact:
        return 0
    chinese_chars = _count_chinese_chars(compact)
    non_chinese_chars = max(0, len(compact) - chinese_chars)
    return max(1, int(chinese_chars * 1.1 + non_chinese_chars / 4) + 1)


def _safe_diary_encouragement(text: str, *, has_strength: bool) -> str:
    fallback = "日記已儲存，謝謝你願意記錄今天。"
    cleaned = text.strip() or fallback
    if has_strength:
        return cleaned
    blocked_phrases = [
        "沒有優勢",
        "未看見優勢",
        "判斷不出優勢",
        "看不出優勢",
        "沒有明確優勢",
        "未判斷出",
    ]
    if any(phrase in cleaned for phrase in blocked_phrases):
        return fallback
    return cleaned


def _mock_analyze(
    message: str,
    error: str = "",
    child_profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if _has_safety_concern(message):
        return _normalize_result(
            {
                "reply_to_child": (
                    "謝謝你把這麼重要的事情說出來，這真的需要被好好照顧。"
                    "你不用一個人撐著，請現在就去找一位可信任的大人、老師、輔導老師或家人陪你。"
                    "如果你正有危險，請立刻離開危險的地方，並請身邊的大人幫你聯絡緊急協助。"
                ),
                "emotion": "需要協助",
                "detected_strengths": [],
                "should_award_tokens": True,
                "tokens_earned": 10,
                "follow_up_question": "你身邊現在有哪一位大人可以馬上陪你嗎？",
                "mode": "mock",
                "error": error,
            },
            message,
        )

    detected = detect_strengths_rule_based(message)
    emotion = _guess_emotion(message)
    if emotion in {"挫折", "低落", "疲累"}:
        reply = (
            "聽起來你今天真的不太容易。謝謝你願意說出來，"
            "這本身就是很勇敢的一小步。你不用一下子就變好，"
            "我們可以先把最卡住的地方慢慢說清楚。"
        )
        if detected:
            reply += f" 我也看到你有一點「{detected[0]['strength_name']}」的影子。"
        reply += " 下一步可以先深呼吸三次，再挑一件最想被理解的事情告訴我。"
    elif detected:
        reply = (
            f"謝謝你跟我分享，這聽起來是很值得記下來的一刻。"
            f"你剛剛說的事情裡，我看到一點「{detected[0]['strength_name']}」。"
        )
        child_id = (child_profile or {}).get("child_id", "")
        profile_case = get_random_strength_case(child_id, detected[0]["strength_name"])
        if profile_case:
            reply += f" 我也想到你過去有一個例子：{profile_case['description']}。"
        reply += " 可以把這件事當成今天的一顆優勢果實，等一下再想想你是怎麼做到的。"
    else:
        reply = (
            "謝謝你願意告訴我。聽起來這件事在你心裡有一點重量，"
            "你願意把它說出來已經很不容易。"
            "我們可以先不急著分對錯，只一起看看到底發生了什麼。"
        )

    follow_up = "你願意再說一點，當時你心裡最明顯的感覺是什麼嗎？"
    return _normalize_result(
        {
            "reply_to_child": reply,
            "emotion": emotion,
            "detected_strengths": detected,
            "should_award_tokens": True,
            "tokens_earned": 10,
            "follow_up_question": follow_up,
            "mode": "mock",
            "error": error,
        },
        message,
    )


def _format_gemini_error(exc: Exception) -> str:
    message = str(exc)
    lowered = message.lower()
    if "503" in lowered or "unavailable" in lowered or "high demand" in lowered:
        return (
            "Gemini API 目前回覆忙碌或暫時不可用，已先使用 mock mode："
            f"{type(exc).__name__}: {message[:260]}"
        )
    if "429" in lowered or "resource_exhausted" in lowered or "quota" in lowered:
        return (
            "Gemini API 配額暫時用完或被限流，已先使用 mock mode："
            f"{type(exc).__name__}: {message[:260]}"
        )
    if "api key" in lowered or "permission" in lowered or "403" in lowered or "401" in lowered:
        return (
            "Gemini API key 或權限可能需要確認，已先使用 mock mode："
            f"{type(exc).__name__}: {message[:260]}"
        )
    if len(message) > 700:
        message = message[:700] + "..."
    return f"Gemini API 呼叫失敗，使用 mock mode：{type(exc).__name__}: {message}"


def _guess_emotion(message: str) -> str:
    if any(word in message for word in ["生氣", "火大", "憤怒"]):
        return "生氣"
    if any(word in message for word in ["緊張", "焦慮", "擔心"]):
        return "緊張"
    if any(word in message for word in ["煩", "考不好", "失敗", "挫折", "不會"]):
        return "挫折"
    if any(word in message for word in ["累", "疲倦", "想睡"]):
        return "疲累"
    if any(word in message for word in ["難過", "低落", "哭"]):
        return "低落"
    if any(word in message for word in ["開心", "高興", "興奮"]):
        return "開心"
    return "平穩"


def _has_safety_concern(message: str) -> bool:
    concern_words = [
        "自殺",
        "不想活",
        "傷害自己",
        "割腕",
        "想死",
        "被打",
        "被傷害",
        "被威脅",
        "家暴",
        "霸凌到受不了",
    ]
    return any(word in message for word in concern_words)


def _normalize_result(result: dict[str, Any], message: str) -> dict[str, Any]:
    normalized = {**DEFAULT_RESULT, **(result or {})}
    detected = normalized.get("detected_strengths")
    if not isinstance(detected, list):
        detected = []
    cleaned = _clean_detected_strengths(detected)
    # Only "demonstrated" counts for tokens, strength records and growth. Intentions
    # ("我希望以後能幫助同學") are kept apart as sprouts: praised, never scored.
    normalized["detected_strengths"] = [item for item in cleaned if item["evidence_type"] == "demonstrated"]
    normalized["sprout_strengths"] = [item for item in cleaned if item["evidence_type"] == "intention"]
    normalized["should_award_tokens"] = bool(normalized.get("should_award_tokens", True))
    normalized["tokens_earned"] = 10 if normalized["should_award_tokens"] else 0
    normalized["reply_to_child"] = str(normalized.get("reply_to_child") or DEFAULT_RESULT["reply_to_child"])
    normalized["emotion"] = str(normalized.get("emotion") or _guess_emotion(message))
    normalized["follow_up_question"] = str(normalized.get("follow_up_question") or "")
    normalized["safety_concern"] = str(normalized.get("safety_concern")).strip().lower() == "true"
    return normalized


def _clean_detected_strengths(detected: list[Any]) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in detected:
        if not isinstance(item, dict) or not item.get("strength_name"):
            continue

        strength_name = normalize_strength_name(str(item["strength_name"]))
        if strength_name not in ALLOWED_STRENGTH_NAMES or strength_name in seen:
            continue
        # "demonstrated" = the child did it; "intention" = a sprout (a wish or plan, not done yet).
        # Anything else (someone else did it, self-doubt) is not evidence of the child's strength.
        evidence_type = str(item.get("evidence_type") or "demonstrated").strip().lower()
        if evidence_type in {"sprout", "萌芽"}:
            evidence_type = "intention"
        if evidence_type not in {"demonstrated", "intention"}:
            continue

        item = dict(item)
        item["strength_name"] = strength_name
        item["evidence_type"] = evidence_type
        if item.get("evidence") and not item.get("evidence_text"):
            item["evidence_text"] = str(item["evidence"])
        item["confidence_level"] = _clean_confidence_level(
            str(item.get("confidence_level") or ""),
            item.get("confidence"),
        )
        item["confidence"] = _confidence_value(item.get("confidence"), item["confidence_level"])
        item["evidence_count"] = _clean_evidence_count(item)
        item["evidence_sources"] = _clean_evidence_sources(item.get("evidence_sources"))
        item["evidence_quotes"] = _clean_evidence_quotes(item.get("evidence_quotes"), item.get("evidence_text"))
        item["evidence_text"] = str(item.get("evidence_text") or (item["evidence_quotes"][0] if item["evidence_quotes"] else ""))
        item["reason"] = str(item.get("reason") or item.get("reasoning_summary") or "")
        item["reasoning_summary"] = str(item.get("reasoning_summary") or item["reason"] or "需要更多觀察。")
        definition = get_strength_definition_by_name(strength_name) or {}
        item["child_friendly_feedback"] = str(
            item.get("child_friendly_feedback")
            or definition.get("child_friendly_description")
            or f"我看到你有一點「{strength_name}」的表現。"
        )
        item["teacher_facing_explanation"] = str(
            item.get("teacher_facing_explanation")
            or (
                f"此觀察依據具體行為文字與「{strength_name}」的行為描述；"
                "不是正式心理測驗結果，紀錄較少時需持續陪伴觀察。"
            )
        )
        cleaned.append(item)
        seen.add(strength_name)
        if len(cleaned) >= 2:
            break
    return cleaned


def _clean_confidence_level(value: str, confidence: Any) -> str:
    lowered = value.strip().lower()
    if lowered in {"high", "medium", "low"}:
        return lowered
    try:
        numeric = float(confidence)
    except (TypeError, ValueError):
        numeric = 0.7
    if numeric >= 0.8:
        return "high"
    if numeric >= 0.55:
        return "medium"
    return "low"


def _confidence_value(value: Any, level: str) -> float:
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        numeric = {"high": 0.86, "medium": 0.68, "low": 0.45}.get(level, 0.68)
    return max(0.0, min(1.0, numeric))


def _clean_evidence_count(item: dict[str, Any]) -> int:
    try:
        count = int(item.get("evidence_count") or 0)
    except (TypeError, ValueError):
        count = 0
    quotes = item.get("evidence_quotes")
    if isinstance(quotes, list):
        count = max(count, len([quote for quote in quotes if str(quote).strip()]))
    if item.get("evidence_text"):
        count = max(count, 1)
    return count


def _clean_evidence_sources(value: Any) -> list[str]:
    if not isinstance(value, list):
        value = [value] if value else ["platform_interaction"]
    source_map = {
        "initial_profile": "counseling_record",
        "counseling_record": "counseling_record",
        "diary": "journal",
        "journal": "journal",
        "todo": "task",
        "task": "task",
        "game": "game_response",
        "game_reflection": "game_response",
        "game_response": "game_response",
        "chat": "platform_interaction",
        "platform_interaction": "platform_interaction",
    }
    sources = []
    for source in value:
        normalized = source_map.get(str(source or "").strip(), "platform_interaction")
        if normalized in ALLOWED_EVIDENCE_SOURCES and normalized not in sources:
            sources.append(normalized)
    return sources or ["platform_interaction"]


def _clean_evidence_quotes(value: Any, fallback: Any) -> list[str]:
    quotes = value if isinstance(value, list) else []
    cleaned = []
    for quote in quotes:
        text = str(quote or "").strip()
        if text:
            cleaned.append(text[:220])
    if not cleaned and fallback:
        cleaned.append(str(fallback).strip()[:220])
    return cleaned[:3]
