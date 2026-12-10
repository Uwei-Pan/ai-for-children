"""Password hashing, login throttling and constant-time secret checks."""

import hmac
import threading
import time

import bcrypt

BCRYPT_PREFIXES = ("$2a$", "$2b$", "$2y$")

MAX_FAILED_ATTEMPTS = 5
LOCKOUT_SECONDS = 5 * 60


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("ascii")


def is_hashed(stored: str) -> bool:
    return str(stored or "").startswith(BCRYPT_PREFIXES)


def verify_password(password: str, stored: str) -> tuple[bool, bool]:
    """Return (matches, needs_rehash).

    Rows from older seed data still hold plain text; they are accepted once and
    flagged so the caller can replace them with a hash.
    """
    stored = str(stored or "")
    if is_hashed(stored):
        try:
            return bcrypt.checkpw(password.encode("utf-8"), stored.encode("ascii")), False
        except ValueError:
            return False, False
    matches = bool(stored) and hmac.compare_digest(password.encode("utf-8"), stored.encode("utf-8"))
    return matches, matches


def secrets_match(given: str, expected: str) -> bool:
    """Constant-time comparison for shared secrets such as the counselor password."""
    return hmac.compare_digest(str(given or "").encode("utf-8"), str(expected or "").encode("utf-8"))


class LoginThrottle:
    """Lock a key (a username, or the counselor page) after repeated failures.

    Kept in process memory, which is enough for one Streamlit server; it resets
    when the server restarts.
    """

    def __init__(self, max_attempts: int = MAX_FAILED_ATTEMPTS, lockout_seconds: int = LOCKOUT_SECONDS):
        self.max_attempts = max_attempts
        self.lockout_seconds = lockout_seconds
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _recent(self, key: str, now: float) -> list[float]:
        return [t for t in self._failures.get(key, []) if now - t < self.lockout_seconds]

    def seconds_locked(self, key: str) -> int:
        now = time.time()
        with self._lock:
            recent = self._recent(key, now)
            self._failures[key] = recent
            if len(recent) < self.max_attempts:
                return 0
            return int(self.lockout_seconds - (now - recent[0])) + 1

    def record_failure(self, key: str) -> None:
        now = time.time()
        with self._lock:
            recent = self._recent(key, now)
            recent.append(now)
            self._failures[key] = recent

    def reset(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


login_throttle = LoginThrottle()
counselor_throttle = LoginThrottle()
