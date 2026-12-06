"""Passcode check, server-side sessions and brute-force throttling."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections import deque
from typing import Callable, Deque, Dict

MIN_PASSCODE_LEN = 6
SESSION_TTL = 12 * 3600  # seconds
MAX_SESSIONS = 256
LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW = 60.0  # seconds
_PASSCODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghjkmnpqrstuvwxyz23456789"  # no look-alikes


def generate_passcode(length: int = 8) -> str:
    return "".join(secrets.choice(_PASSCODE_ALPHABET) for _ in range(length))


def validate_passcode(passcode: str) -> str | None:
    """Return an error message, or None if the passcode is acceptable."""
    if len(passcode) < MIN_PASSCODE_LEN:
        return f"Passcode must be at least {MIN_PASSCODE_LEN} characters"
    return None


def safe_next(target: str | None) -> str:
    """Only allow same-site absolute paths as post-login redirect targets."""
    if not target or not target.startswith("/") or target.startswith("//"):
        return "/"
    if "\\" in target or any(ord(c) < 32 for c in target):
        return "/"
    return target


class AuthManager:
    def __init__(self, passcode: str, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._key = secrets.token_bytes(32)
        self._digest = self._mac(passcode)
        self._lock = threading.Lock()
        self._sessions: Dict[str, float] = {}
        self._failures: Dict[str, Deque[float]] = {}

    def _mac(self, value: str) -> bytes:
        return hmac.new(self._key, value.encode("utf-8"), hashlib.sha256).digest()

    # --- passcode -----------------------------------------------------------------
    def check_passcode(self, candidate: str) -> bool:
        return hmac.compare_digest(self._mac(candidate), self._digest)

    # --- throttling ---------------------------------------------------------------
    def retry_after(self, ip: str) -> int:
        """Seconds the client must wait before another attempt (0 = allowed now)."""
        now = self._clock()
        with self._lock:
            hits = self._failures.get(ip)
            if not hits:
                return 0
            while hits and now - hits[0] >= LOGIN_WINDOW:
                hits.popleft()
            if not hits:
                del self._failures[ip]
                return 0
            if len(hits) >= LOGIN_MAX_FAILURES:
                return max(1, int(LOGIN_WINDOW - (now - hits[0])) + 1)
            return 0

    def record_failure(self, ip: str) -> None:
        now = self._clock()
        with self._lock:
            if len(self._failures) > 1024:  # bound memory under address spraying
                self._failures.pop(next(iter(self._failures)))
            self._failures.setdefault(ip, deque()).append(now)

    def clear_failures(self, ip: str) -> None:
        with self._lock:
            self._failures.pop(ip, None)

    # --- sessions -----------------------------------------------------------------
    def create_session(self) -> str:
        token = secrets.token_urlsafe(32)
        now = self._clock()
        with self._lock:
            self._prune(now)
            while len(self._sessions) >= MAX_SESSIONS:
                self._sessions.pop(min(self._sessions, key=self._sessions.get))
            self._sessions[token] = now + SESSION_TTL
        return token

    def validate_session(self, token: str | None) -> bool:
        if not token:
            return False
        now = self._clock()
        with self._lock:
            expiry = self._sessions.get(token)
            if expiry is None:
                return False
            if expiry <= now:
                del self._sessions[token]
                return False
            return True

    def end_session(self, token: str | None) -> None:
        if token:
            with self._lock:
                self._sessions.pop(token, None)

    def _prune(self, now: float) -> None:
        for tok in [t for t, exp in self._sessions.items() if exp <= now]:
            del self._sessions[tok]
