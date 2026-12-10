"""Counselor password gate shared by teacher-only views.

Unlocks with the counselor review password (constant-time compare, lockout after
repeated failures) and locks again after 15 idle minutes.
"""

import time

import streamlit as st

from pages.todo import _get_counselor_task_review_password, _missing_review_password_message
from services.security_service import counselor_throttle, secrets_match

UNLOCK_IDLE_SECONDS = 15 * 60


def counselor_unlocked(key: str, *, lock_label: str = "鎖定此頁") -> bool:
    """Show the unlock form or a lock button; return True while unlocked."""
    unlocked_at = st.session_state.get(key)
    if unlocked_at and (not isinstance(unlocked_at, (int, float)) or time.time() - unlocked_at > UNLOCK_IDLE_SECONDS):
        st.session_state.pop(key, None)
        st.info("閒置超過 15 分鐘，已自動鎖定，請重新輸入密碼。")
        unlocked_at = None
    if not unlocked_at:
        _render_unlock(key)
        return False
    st.session_state[key] = time.time()
    if st.button(lock_label, icon=":material/lock:", key=f"{key}_lock"):
        st.session_state.pop(key, None)
        st.rerun()
    return True


def _render_unlock(key: str) -> None:
    expected = _get_counselor_task_review_password()
    if not expected:
        st.warning(_missing_review_password_message())
        return
    with st.form(f"{key}_form"):
        password = st.text_input("輔導員密碼", type="password")
        if st.form_submit_button("進入"):
            locked = counselor_throttle.seconds_locked("counselor")
            if locked:
                st.error(f"密碼錯太多次，請 {max(1, locked // 60)} 分鐘後再試。")
                return
            if secrets_match(password, expected):
                counselor_throttle.reset("counselor")
                st.session_state[key] = time.time()
                st.rerun()
            counselor_throttle.record_failure("counselor")
            st.error("密碼不正確。")
