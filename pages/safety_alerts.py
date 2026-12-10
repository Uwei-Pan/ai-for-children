import json
from typing import Any

import streamlit as st

from database.db_connection import DatabaseConnectionError
from pages.counselor_gate import counselor_unlocked
from services.safety_service import CATEGORY_LABELS, list_alerts, resolve_alert, to_taipei_time


SOURCE_LABELS = {"chat": "聊天", "diary": "日記"}
# The page holds children's crisis messages; it locks again after 15 idle minutes.
UNLOCK_KEY = "safety_alerts_unlocked"


def render() -> None:
    st.title("輔導員警示")
    st.caption("孩子在聊天或日記中提到可能的危機時，會記錄在這裡。這一頁只給輔導老師使用。時間為台灣時間。")

    if not counselor_unlocked(UNLOCK_KEY):
        return

    try:
        open_alerts = list_alerts("open")
        resolved_alerts = list_alerts("resolved", limit=30)
    except DatabaseConnectionError as exc:
        st.error(str(exc))
        return

    st.subheader(f"待處理（{len(open_alerts)}）")
    if not open_alerts:
        st.success("目前沒有待處理的警示。")
    for alert in open_alerts:
        _render_alert(alert, resolvable=True)

    with st.expander(f"最近已處理（{len(resolved_alerts)}）"):
        for alert in resolved_alerts:
            _render_alert(alert, resolvable=False)


def _render_alert(alert: dict[str, Any], *, resolvable: bool) -> None:
    category = CATEGORY_LABELS.get(alert["category"], alert["category"])
    source = SOURCE_LABELS.get(alert["source_type"], alert["source_type"])
    name = alert.get("child_name") or alert["child_id"]
    terms = _matched_terms(alert.get("matched_terms"))
    with st.container(border=True):
        created = to_taipei_time(alert.get("created_ts"))
        created_text = f"{created:%Y-%m-%d %H:%M}" if created else ""
        st.markdown(f"**{name}**　·　{category}　·　{source}　·　{created_text}")
        # st.text never renders markdown/HTML, so the child's words are shown as written.
        st.text(alert["excerpt"])
        if terms:
            st.caption("觸發字詞：" + "、".join(terms))
        if resolvable and st.button("標記為已處理", key=f"resolve_alert_{alert['id']}"):
            resolve_alert(alert["id"])
            st.rerun()
        resolved = to_taipei_time(alert.get("resolved_ts"))
        if not resolvable and resolved:
            st.caption(f"處理時間：{resolved:%Y-%m-%d %H:%M}")


def _matched_terms(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item) for item in value]
    try:
        parsed = json.loads(value or "[]")
    except (TypeError, ValueError):
        return []
    return [str(item) for item in parsed] if isinstance(parsed, list) else []
