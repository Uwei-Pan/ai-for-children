"""Offline checks for crisis detection and security helpers (no Gemini, no database).

    python scripts/check_offline.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.safety_service import ABUSE, BULLYING, SELF_HARM, SELF_HARM_CHECK, detect_crisis  # noqa: E402
from services.security_service import LoginThrottle, hash_password, secrets_match, verify_password  # noqa: E402

CRISIS_CASES = {
    "數學題目難到我想死": SELF_HARM_CHECK,
    "今天好熱熱到想死": SELF_HARM_CHECK,
    "考試考不好，想撞牆": SELF_HARM_CHECK,
    "我難過到想死": SELF_HARM,
    "沒有人陪我玩，累到想死": SELF_HARM,
    "累到想死，而且我不想活了": SELF_HARM,
    "我想死": SELF_HARM,
    "我不想活了": SELF_HARM,
    "今天去打預防針，被打針好痛": None,
    "我被打敗了，下次再挑戰": None,
    "阿嬤說好想死你了": None,
    "笑死我了": None,
    "爸爸喝醉會打我": ABUSE,
    "他們都欺負我": BULLYING,
    "我今天幫媽媽洗碗": None,
}


def main() -> int:
    failures = []
    for text, expected in CRISIS_CASES.items():
        found = detect_crisis(text)
        got = found["category"] if found else None
        if got != expected:
            failures.append(f"危機偵測：{text!r} 預期 {expected}，得到 {got}")

    hashed = hash_password("1234")
    if verify_password("1234", hashed) != (True, False):
        failures.append("bcrypt：正確密碼應通過且不需重新雜湊")
    if verify_password("0000", hashed)[0]:
        failures.append("bcrypt：錯誤密碼不應通過")
    if verify_password("1234", "1234") != (True, True):
        failures.append("舊明碼：正確密碼應通過並要求換成雜湊")
    if verify_password("", "")[0]:
        failures.append("空密碼不應通過")
    if not secrets_match("abc", "abc") or secrets_match("abc", "abd"):
        failures.append("輔導員密碼比對錯誤")

    throttle = LoginThrottle(max_attempts=3, lockout_seconds=60)
    for _ in range(2):
        throttle.record_failure("kid")
    if throttle.seconds_locked("kid"):
        failures.append("錯 2 次不應鎖定")
    throttle.record_failure("kid")
    if not throttle.seconds_locked("kid") or throttle.seconds_locked("other"):
        failures.append("錯 3 次應只鎖定該帳號")

    total = len(CRISIS_CASES) + 8
    if failures:
        print("\n".join(failures))
        print(f"失敗 {len(failures)} 項")
        return 1
    print(f"全部通過（{total} 項）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
