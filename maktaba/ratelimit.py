"""In-process sliding-window rate limiter."""
from __future__ import annotations

import threading
import time
from collections import deque
from typing import Deque, Dict, Tuple


class RateLimiter:
    def __init__(self) -> None:
        self._hits: Dict[str, Tuple[float, Deque[float]]] = {}
        self._lock = threading.Lock()
        self._next_sweep = 0.0

    def _bucket(self, key: str, window: float, now: float) -> Deque[float]:
        if now > self._next_sweep:
            # Keys include client addresses, so idle ones must not accumulate.
            self._hits = {k: v for k, v in self._hits.items() if v[1] and now - v[1][-1] < v[0]}
            self._next_sweep = now + 60
        _, hits = self._hits.setdefault(key, (window, deque()))
        while hits and now - hits[0] >= window:
            hits.popleft()
        return hits

    def allow(self, key: str, limit: int, window: float) -> bool:
        """Record an attempt; False when the key is over its limit."""
        now = time.monotonic()
        with self._lock:
            hits = self._bucket(key, window, now)
            if len(hits) >= limit:
                return False
            hits.append(now)
            return True

    def blocked(self, key: str, limit: int, window: float) -> bool:
        """Whether the key is over its limit, without recording an attempt."""
        with self._lock:
            return len(self._bucket(key, window, time.monotonic())) >= limit
