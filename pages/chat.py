import json
import uuid
from datetime import datetime
from html import escape
from typing import Any

import streamlit as st

from database.db_connection import DatabaseConnectionError
from services.ai_call_log_service import record_ai_call, usage_summary
from services.ai_service import analyze_child_message
from services.chat_reward_service import evaluate_chat_token_events, token_event_total
from services.chat_session_service import list_chat_sessions, save_chat_session
from services.chat_usage_service import (
    can_use_chat_ai,
    chat_limit_reply,
    estimate_text_tokens,
    get_chat_ai_usage,
    record_chat_ai_usage,
)
from services.child_service import get_child
from services.safety_service import AI_FLAGGED, crisis_reply, detect_crisis, record_alert
from services.sprout_service import record_sprouts
from services.strength_service import save_chat_log, save_child_strength
from services.token_service import award_chat_tokens


DEFAULT_QUICK_PROMPTS = [
    "我今天有點不開心",
    "今天做了一件很棒的事",
    "我想知道我的亮點",
    "可以鼓勵我一下嗎？",
    "請給我一個小任務",
]
CHAT_REQUEST_TOKEN_RESERVE = 900


def render() -> None:
    st.markdown('<div class="chat-page-scope"></div>', unsafe_allow_html=True)
    child_id = st.session_state.get("child_id")
    try:
        child = get_child(child_id)
    except DatabaseConnectionError as exc:
        st.error(str(exc))
        return

    if not child:
        st.error("請先登入。")
        return

    session = _get_current_session(child)
    _init_quick_prompts()
    st.markdown(
        f"""
        <div class="kid-hero">
            <p class="kid-hero-title">和AI小幫手聊聊</p>
            <p class="kid-hero-copy">{escape(str(child["name"]))}，這裡只會顯示本次聊天；過去紀錄收在下方，不會混在一起。</p>
        </div>
        """,
        unsafe_allow_html=True,
    )
    st.caption(f"目前代幣：{child['tokens']}")
    _render_chat_ai_usage(child["child_id"])

    notice = st.session_state.pop("chat_notice", None)
    if notice:
        _render_notice(notice)

    loading_slot = _render_current_chat(session)
    _render_input(child, session, loading_slot)
    _render_close_controls(child, session)
    _render_history(child["child_id"])
    _render_research_panel()


def _get_current_session(child: dict[str, Any]) -> dict[str, Any]:
    child_id = child["child_id"]
    session = st.session_state.get("active_chat_session")
    if not session or session.get("student_id") != child_id or session.get("closed_at"):
        session = _new_session(child_id)
        st.session_state["active_chat_session"] = session
        st.session_state["chat_confirm_close"] = False
    return session


def _new_session(child_id: str) -> dict[str, Any]:
    return {
        "session_id": str(uuid.uuid4()),
        "student_id": child_id,
        "created_at": _now_iso(),
        "closed_at": None,
        "messages": [],
        "token_events": [],
    }


def _init_quick_prompts() -> None:
    if "chat_quick_prompts" not in st.session_state:
        st.session_state["chat_quick_prompts"] = list(DEFAULT_QUICK_PROMPTS)
    else:
        st.session_state["chat_quick_prompts"] = _unique_prompts(st.session_state["chat_quick_prompts"])


def _get_quick_prompts() -> list[str]:
    return _unique_prompts(st.session_state.get("chat_quick_prompts", DEFAULT_QUICK_PROMPTS))


def _unique_prompts(prompts: Any) -> list[str]:
    if not isinstance(prompts, list):
        prompts = list(DEFAULT_QUICK_PROMPTS)
    unique: list[str] = []
    for prompt in prompts:
        cleaned = str(prompt).strip()
        if cleaned and cleaned not in unique:
            unique.append(cleaned)
    return unique or list(DEFAULT_QUICK_PROMPTS)


def _example_label(prompt: str) -> str:
    cleaned = str(prompt).strip()
    return _strip_example_prefix(cleaned)


def _strip_example_prefix(prompt: str) -> str:
    return str(prompt).strip().removeprefix("例如：").strip()


def _render_current_chat(session: dict[str, Any]):
    st.markdown('<p class="kid-section-title">本次聊天</p>', unsafe_allow_html=True)
    if not session["messages"]:
        st.markdown(
            """
            <div class="kid-card">
                新的聊天已準備好。你可以先用一句話告訴小幫手今天發生了什麼，或點下面的小提示開始。
            </div>
            """,
            unsafe_allow_html=True,
        )
        return st.empty()

    for message in session["messages"]:
        role = message.get("role", "assistant")
        name = "你" if role == "user" else "AI小幫手"
        _render_bubble(role, name, message.get("content", ""))
        if role == "assistant" and message.get("detected_strengths"):
            _render_strength_chips(message["detected_strengths"])
    return st.empty()


def _render_input(child: dict[str, Any], session: dict[str, Any], loading_slot) -> None:
    with st.form("chat_form", clear_on_submit=True, border=True):
        message = st.text_area(
            "輸入本次想聊的內容",
            height=96,
            placeholder="我今天有點生氣，因為我覺得被誤會。",
        )
        submitted = st.form_submit_button("送出給小幫手", use_container_width=True)

    st.caption("也可以點一個提示快速開始，這些只是例子：")
    quick_prompts = _get_quick_prompts()
    if quick_prompts:
        cols = st.columns(len(quick_prompts))
        for index, prompt in enumerate(quick_prompts):
            with cols[index]:
                if st.button(_example_label(prompt), key=f"chat_suggestion_{index}", use_container_width=True):
                    if _submit_message(
                        child,
                        session,
                        _strip_example_prefix(prompt),
                        loading_slot,
                        is_suggestion=True,
                    ):
                        st.rerun()

    if submitted:
        cleaned = message.strip()
        if not cleaned:
            st.warning("可以先打幾個字，慢慢說就好。")
            return
        if _submit_message(child, session, cleaned, loading_slot):
            st.rerun()


def _submit_message(
    child: dict[str, Any],
    session: dict[str, Any],
    cleaned: str,
    loading_slot,
    *,
    is_suggestion: bool = False,
) -> bool:
    prior_user_messages = [
        message["content"]
        for message in session["messages"]
        if message.get("role") == "user"
    ]
    estimated_next_tokens = max(CHAT_REQUEST_TOKEN_RESERVE, estimate_text_tokens(cleaned))
    try:
        allowed, _usage = can_use_chat_ai(child["child_id"], estimated_next_tokens)
    except DatabaseConnectionError as exc:
        st.error(str(exc))
        return False

    session["messages"].append({"role": "user", "content": cleaned, "created_at": _now_iso()})
    user_message_index = len(session["messages"]) - 1

    with loading_slot.container():
        _render_bubble("user", "你", cleaned)
        _render_thinking_bubble()

    # Crisis messages get a fixed reply and a counselor alert, before any AI call or usage limit.
    crisis = detect_crisis(cleaned)
    if crisis:
        loading_slot.empty()
        _append_crisis_reply(child, session, cleaned, crisis["category"], crisis["matched_terms"], is_suggestion)
        return True

    if not allowed:
        loading_slot.empty()
        assistant_reply = chat_limit_reply(child.get("name", "孩子"))
        session["messages"].append(
            {
                "role": "assistant",
                "content": assistant_reply,
                "created_at": _now_iso(),
                "emotion": "平穩",
                "detected_strengths": [],
                "tokens_earned": 0,
                "follow_up_question": "",
                "mode": "limit",
                "error": "",
                "source": "suggestion" if is_suggestion else "typed",
            }
        )
        st.session_state["active_chat_session"] = session
        st.session_state["chat_notice"] = {
            "type": "warning",
            "text": "小幫手今天太累了，24 小時後會恢復精神。",
        }
        return True

    result = analyze_child_message(child, cleaned, history=session["messages"][:user_message_index])
    st.session_state["last_ai_debug"] = {
        "message": cleaned,
        "ai_mode": result.get("ai_mode", "baseline"),
        "usage": result.get("usage", {}),
        "rag": result.get("rag", {}),
        "rag_error": result.get("rag_error", ""),
        "detected": [item.get("strength_name") for item in result.get("detected_strengths", [])],
        "sprouts": [item.get("strength_name") for item in result.get("sprout_strengths", [])],
    }
    if result.get("mode") == "gemini":
        try:
            record_ai_call(child["child_id"], "chat", result)
        except DatabaseConnectionError:
            pass  # research logging must never block the chat
        tokens_used = int(result.get("estimated_tokens_used") or 0)
        if tokens_used <= 0:
            tokens_used = estimated_next_tokens + estimate_text_tokens(result.get("reply_to_child", ""))
        try:
            record_chat_ai_usage(child["child_id"], tokens_used)
        except DatabaseConnectionError:
            st.warning("小幫手疲勞度暫時無法更新，但這次回覆已完成。")

    if result.get("safety_concern"):
        loading_slot.empty()
        _append_crisis_reply(child, session, cleaned, AI_FLAGGED, [], is_suggestion, ai_reply=result["reply_to_child"])
        return True

    if result.get("sprout_strengths") and not is_suggestion:
        # Sprouts are only recorded for teachers: no tokens, no strength score.
        try:
            record_sprouts(child["child_id"], "chat", cleaned, result["sprout_strengths"])
        except DatabaseConnectionError:
            pass

    # A sprout ("我希望以後能…") only gets verbal praise: no tokens of any kind.
    sprout_only = bool(result.get("sprout_strengths")) and not result["detected_strengths"]
    if is_suggestion or sprout_only:
        token_events = []
        tokens_earned = 0
    elif _needs_detail_first(cleaned, result.get("emotion", "")):
        token_events = []
        tokens_earned = 0
    else:
        token_events = evaluate_chat_token_events(
            cleaned,
            result["detected_strengths"],
            prior_user_messages,
            user_message_index,
        )
        tokens_earned = token_event_total(token_events)
    if tokens_earned:
        try:
            award_chat_tokens(child["child_id"], tokens_earned)
        except DatabaseConnectionError as exc:
            loading_slot.empty()
            st.error(str(exc))
            return False

    loading_slot.empty()
    session["token_events"].extend(token_events)
    assistant_reply = _with_token_guidance(
        result["reply_to_child"],
        tokens_earned,
        token_events,
        result["emotion"],
        include_guidance=not is_suggestion,
    )
    session["messages"].append(
        {
            "role": "assistant",
            "content": assistant_reply,
            "created_at": _now_iso(),
            "emotion": result["emotion"],
            "detected_strengths": result["detected_strengths"],
            "tokens_earned": tokens_earned,
            "follow_up_question": result.get("follow_up_question", ""),
            "mode": result.get("mode", "mock"),
            "error": result.get("error", ""),
            "source": "suggestion" if is_suggestion else "typed",
        }
    )
    st.session_state["active_chat_session"] = session
    if result.get("mode") == "gemini":
        st.session_state["chat_notice"] = {
            "type": "success",
            "text": "AI 小幫手已回覆成功",
        }
    elif result.get("error"):
        st.session_state["chat_notice"] = {
            "type": "warning",
            "text": "Gemini 暫時連不上，現在使用 mock 練習回覆。",
        }
    return True


def _append_crisis_reply(
    child: dict[str, Any],
    session: dict[str, Any],
    cleaned: str,
    category: str,
    matched_terms: list[str],
    is_suggestion: bool,
    *,
    ai_reply: str = "",
) -> None:
    """Reply with fixed help resources, award nothing, and alert counselors."""
    try:
        record_alert(child["child_id"], "chat", category, cleaned, matched_terms)
    except DatabaseConnectionError:
        # The child must still get the help message even if the alert cannot be stored.
        st.session_state["chat_notice"] = {
            "type": "warning",
            "text": "警示暫時無法記錄，請直接告訴老師或輔導老師。",
        }
    else:
        st.session_state["chat_notice"] = {
            "type": "info",
            "text": "小幫手已經請輔導老師來關心你。",
        }
    reply = crisis_reply(category)
    if ai_reply:
        reply = f"{ai_reply}\n\n{reply}"
    session["messages"].append(
        {
            "role": "assistant",
            "content": reply,
            "created_at": _now_iso(),
            "emotion": "需要關心",
            "detected_strengths": [],
            "tokens_earned": 0,
            "follow_up_question": "",
            "mode": "safety",
            "error": "",
            "source": "suggestion" if is_suggestion else "typed",
        }
    )
    st.session_state["active_chat_session"] = session


def _render_chat_ai_usage(child_id: str) -> None:
    try:
        usage = get_chat_ai_usage(child_id)
    except DatabaseConnectionError:
        return
    used = int(usage.get("used_tokens") or 0)
    limit = int(usage.get("limit_tokens") or 1)
    fatigue = min(1.0, max(0.0, used / max(1, limit)))
    st.progress(fatigue, text=f"小幫手疲勞度：{_fatigue_label(fatigue)}")


def _fatigue_label(value: float) -> str:
    if value >= 1:
        return "需要休息"
    if value >= 0.75:
        return "快累了"
    if value >= 0.45:
        return "有點累"
    return "精神飽滿"


def _needs_detail_first(message: str, emotion: str) -> bool:
    negative_emotions = {"生氣", "緊張", "挫折", "疲累", "低落", "委屈", "難過", "焦慮", "害怕", "失望"}
    negative_words = [
        "被罵",
        "罵了",
        "誤會",
        "被誤會",
        "記點",
        "很煩",
        "生氣",
        "難過",
        "委屈",
        "不開心",
        "焦慮",
        "害怕",
        "失望",
        "挫折",
        "哭",
        "討厭",
        "壓力",
    ]
    text = str(message or "")
    return str(emotion or "") in negative_emotions or any(word in text for word in negative_words)


def _render_close_controls(child: dict[str, Any], session: dict[str, Any]) -> None:
    st.markdown('<p class="kid-section-title">結束本次聊天</p>', unsafe_allow_html=True)
    if not session["messages"]:
        st.caption("本次還沒有對話，開始聊天後就可以儲存成歷史紀錄。")
        return

    if st.button("關閉本次聊天", use_container_width=True):
        st.session_state["chat_confirm_close"] = True
        st.rerun()

    if not st.session_state.get("chat_confirm_close"):
        return

    st.markdown(
        """
        <div class="chat-confirm-card">
            確定要關閉本次聊天嗎？關閉後，這段對話會儲存到歷史聊天紀錄中。
        </div>
        """,
        unsafe_allow_html=True,
    )
    col_yes, col_no = st.columns(2)
    with col_yes:
        if st.button("是，關閉並儲存", use_container_width=True):
            _close_session(child, session)
            st.rerun()
    with col_no:
        if st.button("否，繼續聊天", use_container_width=True):
            st.session_state["chat_confirm_close"] = False
            st.rerun()


def _close_session(child: dict[str, Any], session: dict[str, Any]) -> None:
    session["closed_at"] = _now_iso()
    save_chat_session(session)
    try:
        _save_session_to_legacy_chat_logs(child["child_id"], session)
        _save_detected_strengths(child["child_id"], session)
    except DatabaseConnectionError as exc:
        st.error(str(exc))
        return

    st.session_state["active_chat_session"] = _new_session(child["child_id"])
    st.session_state["chat_confirm_close"] = False
    st.session_state["chat_notice"] = {
        "type": "success",
        "text": "本次聊天已儲存到歷史紀錄，新的聊天已準備好。",
    }


def _save_session_to_legacy_chat_logs(child_id: str, session: dict[str, Any]) -> None:
    messages = session.get("messages", [])
    for index, message in enumerate(messages):
        if message.get("role") != "user":
            continue
        assistant = _next_assistant_message(messages, index)
        if not assistant:
            continue
        save_chat_log(
            child_id=child_id,
            user_message=message.get("content", ""),
            ai_reply=assistant.get("content", ""),
            emotion=assistant.get("emotion", ""),
            detected_strengths=assistant.get("detected_strengths", []),
            tokens_earned=int(assistant.get("tokens_earned", 0)),
        )


def _save_detected_strengths(child_id: str, session: dict[str, Any]) -> None:
    messages = session.get("messages", [])
    for index, message in enumerate(messages):
        if message.get("role") != "assistant":
            continue
        evidence = _previous_user_content(messages, index)
        for strength in message.get("detected_strengths", []):
            save_child_strength(
                child_id=child_id,
                strength_name=strength["strength_name"],
                source="chat",
                evidence_text=strength.get("evidence_text") or evidence,
                confidence=float(strength.get("confidence") or 0.7),
            )


def _render_history(child_id: str) -> None:
    sessions = list_chat_sessions(child_id, limit=10)
    with st.expander("歷史聊天紀錄", expanded=False):
        if not sessions:
            st.caption("目前還沒有歷史聊天紀錄。")
            return
        for session in sessions:
            label = _session_label(session)
            with st.container(border=True):
                st.write(f"**{label}**")
                st.caption(
                    f"訊息 {len(session.get('messages', []))} 則｜"
                    f"代幣 +{token_event_total(session.get('token_events', []))}"
                )
                with st.expander("查看原始對話", expanded=False):
                    for message in session.get("messages", []):
                        name = "你" if message.get("role") == "user" else "AI小幫手"
                        st.markdown(f"**{name}：** {message.get('content', '')}")


def _with_token_guidance(
    reply: str,
    tokens_earned: int,
    token_events: list[dict[str, Any]],
    emotion: str,
    *,
    include_guidance: bool = True,
) -> str:
    if not include_guidance:
        return reply
    if emotion == "需要協助":
        return reply
    if tokens_earned > 0:
        reason_text = _token_reason_text(token_events)
        return f"{reply}\n\n我看見你{reason_text}，獲得 +{tokens_earned} 優勢代幣。"
    if "？" in reply or "?" in reply:
        # The reply already asks one question; a second generic one would overload the child.
        return reply
    return (
        f"{reply}\n\n我還需要多一點故事，才能更好看見你的亮點。"
        "你可以再告訴我：當時發生了什麼事，或你做了什麼選擇嗎？"
    )


def _token_reason_text(token_events: list[dict[str, Any]]) -> str:
    labels = {
        "shared_specific_event": "分享了具體事件",
        "shared_feeling": "說出了自己的感受",
        "shared_action_or_choice": "說出了行動或選擇",
        "showed_strength": "展現了很棒的亮點",
        "completed_small_task": "完成了小任務或反思",
    }
    reasons = [labels.get(event.get("reason"), "認真分享") for event in token_events]
    return "、".join(dict.fromkeys(reasons))


def _render_notice(notice: dict[str, str]) -> None:
    if notice.get("type") == "warning":
        st.warning(notice.get("text", ""))
    else:
        st.markdown(
            f"""
            <style>
              @keyframes chatNoticeFadeOut {{
                0%, 84% {{
                  opacity: 1;
                  transform: translateY(0);
                  max-height: 80px;
                  margin-bottom: 0.75rem;
                }}
                100% {{
                  opacity: 0;
                  transform: translateY(-4px);
                  max-height: 0;
                  margin-bottom: 0;
                  padding-top: 0;
                  padding-bottom: 0;
                  visibility: hidden;
                }}
              }}

              .chat-auto-success-notice {{
                padding: 0.7rem 0.95rem;
                margin: 0.35rem 0 0.75rem;
                border-radius: 16px;
                border: 1px solid rgba(22, 101, 52, 0.2);
                background: linear-gradient(135deg, rgba(220, 252, 231, 0.96), rgba(209, 250, 229, 0.86));
                color: #166534;
                font-weight: 900;
                box-shadow: 0 8px 20px rgba(95, 111, 143, 0.12);
                overflow: hidden;
                animation: chatNoticeFadeOut 5s ease forwards;
              }}
            </style>
            <div class="chat-auto-success-notice">{escape(notice.get("text", ""))}</div>
            """,
            unsafe_allow_html=True,
        )


def _render_thinking_bubble() -> None:
    st.markdown(
        """
        <div class="chat-message-row is-ai">
            <div class="chat-bubble chat-bubble-ai chat-thinking-bubble">
                <span class="chat-name">AI小幫手</span>
                <span class="chat-thinking-text">
                    <span class="thinking-dots" aria-label="AI 小幫手正在思考">
                        <span></span><span></span><span></span>
                    </span>
                    <span>思考中</span>
                </span>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _render_bubble(role: str, name: str, content: str) -> None:
    bubble_class = "chat-bubble-user" if role == "user" else "chat-bubble-ai"
    row_class = "is-user" if role == "user" else "is-ai"
    st.markdown(
        f"""
        <div class="chat-message-row {row_class}">
            <div class="chat-bubble {bubble_class}">
                <span class="chat-name">{escape(name)}</span>
                <span class="chat-text">{escape(str(content))}</span>
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _render_strength_chips(strengths: list[dict[str, Any]]) -> None:
    color_classes = ["chip-a", "chip-b", "chip-c", "chip-d", "chip-e", "chip-f"]
    chips = []
    for index, strength in enumerate(strengths):
        strength_name = strength.get("strength_name", "優勢")
        chip_class = color_classes[index % len(color_classes)]
        chips.append(
            f'<span class="strength-chip {chip_class}" title="你正在展現這個亮點">'
            f'{escape(str(strength_name))}</span>'
        )
    st.markdown(f'<div class="kid-badge-row">{"".join(chips)}</div>', unsafe_allow_html=True)


def _next_assistant_message(messages: list[dict[str, Any]], start_index: int) -> dict[str, Any] | None:
    for message in messages[start_index + 1 :]:
        if message.get("role") == "assistant":
            return message
        if message.get("role") == "user":
            return None
    return None


def _previous_user_content(messages: list[dict[str, Any]], start_index: int) -> str:
    for message in reversed(messages[:start_index]):
        if message.get("role") == "user":
            return str(message.get("content", ""))
    return ""


def _session_label(session: dict[str, Any]) -> str:
    closed_at = session.get("closed_at") or session.get("created_at") or ""
    return closed_at.replace("T", " ")[:19] if closed_at else "未命名聊天"


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


AI_MODE_LABELS = {"baseline": "現在的做法（24 項定義全部放進提示詞）", "rag": "RAG（檢索候選品格與老師回應範例）"}


def _render_research_panel() -> None:
    """POC demo controls: switch AI mode and see what retrieval found. Not meant for children."""
    with st.expander("研究模式（POC 展示用）", icon=":material/science:"):
        current = st.session_state.get("ai_mode_override") or "baseline"
        choice = st.radio(
            "AI 模式",
            list(AI_MODE_LABELS),
            index=list(AI_MODE_LABELS).index(current) if current in AI_MODE_LABELS else 0,
            format_func=AI_MODE_LABELS.get,
            key="ai_mode_radio",
        )
        st.session_state["ai_mode_override"] = choice

        debug = st.session_state.get("last_ai_debug")
        if debug:
            usage = debug.get("usage") or {}
            st.markdown(f"**上一則訊息**：{escape(debug['message'])}")
            cols = st.columns(4)
            cols[0].metric("模式", "RAG" if debug["ai_mode"] == "rag" else "現在的做法")
            cols[1].metric("輸入 tokens", usage.get("prompt_tokens", "—"))
            cols[2].metric("檢索毫秒", usage.get("retrieval_ms", "—"))
            cols[3].metric("LLM 毫秒", usage.get("llm_ms", "—"))
            st.caption(
                "做到了：" + ("、".join(debug["detected"]) or "無")
                + "　萌芽：" + ("、".join(debug.get("sprouts", [])) or "無")
            )
            if debug.get("rag_error"):
                st.warning("RAG 無法使用，已改用現在的做法：" + debug["rag_error"])
            rag = debug.get("rag") or {}
            if rag:
                if rag.get("fallback"):
                    st.info(f"最相似的例句只有 {rag.get('top_score', 0):.2f}（低於 0.88），這次退回放入全部 24 項定義。")

                def _candidate_label(c):
                    if c.get("from") == "definition":
                        return f"{c['strength_name']}（定義）"
                    return f"{c['strength_name']}（{c['best_score']:.2f}）"

                st.caption("候選品格：" + ("、".join(_candidate_label(c) for c in rag.get("candidates", [])) or "無"))
                kind_labels = {"demonstrated": "做到了", "intention": "萌芽", "none": "沒有"}
                st.dataframe(
                    [
                        {
                            "相似句子": e["text"],
                            "標籤": e["label"],
                            "類型": kind_labels.get(e.get("evidence_type", ""), ""),
                            "來源": "AI 生成" if e.get("source") == "ai_generated_unreviewed" else "真實資料",
                            "相似度": e["score"],
                        }
                        for e in rag.get("examples", [])
                    ],
                    hide_index=True,
                    width="stretch",
                )
                replies = rag.get("reply_examples", [])
                if replies:
                    st.markdown("**參考的老師回應（情境 → 回應）**")
                    for reply in replies:
                        st.text(reply)
        try:
            summary = usage_summary()
        except DatabaseConnectionError:
            summary = []
        if summary:
            st.markdown("**累計用量（真實 token 數）**")
            st.dataframe(
                [
                    {
                        "模式": "RAG" if row["ai_mode"] == "rag" else "現在的做法",
                        "呼叫次數": row["calls"],
                        "平均輸入 tokens": row["avg_prompt_tokens"],
                        "平均輸出 tokens": row["avg_output_tokens"],
                        "平均快取 tokens": row["avg_cached_tokens"],
                        "平均毫秒": row["avg_ms"],
                    }
                    for row in summary
                ],
                hide_index=True,
                width="stretch",
            )
