"""Thread-safe ring buffer of recent requests, read directly by the GUI."""

from __future__ import annotations

import threading
from collections import deque
from datetime import datetime
from typing import Deque, List, NamedTuple, Tuple


class LogEntry(NamedTuple):
    seq: int
    time: str
    ip: str
    method: str
    path: str
    status: str


class RequestLog:
    def __init__(self, maxlen: int = 500):
        self._entries: Deque[LogEntry] = deque(maxlen=maxlen)
        self._seq = 0
        self._lock = threading.Lock()

    def add(self, ip: str, method: str, path: str, status: int | str) -> None:
        with self._lock:
            self._seq += 1
            self._entries.append(
                LogEntry(self._seq, datetime.now().strftime("%H:%M:%S"), ip, method, path[:200], str(status))
            )

    def since(self, seq: int) -> Tuple[int, List[LogEntry]]:
        """Entries newer than `seq`, plus the newest sequence number."""
        with self._lock:
            return self._seq, [e for e in self._entries if e.seq > seq]
