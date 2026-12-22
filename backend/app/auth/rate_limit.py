"""In-memory sliding-window rate limiter using an injectable UTC clock."""

from __future__ import annotations

import math
from collections import defaultdict, deque
from threading import Lock

from app.clock import Clock


class SlidingWindowRateLimiter:
    def __init__(self, max_requests: int, window_seconds: int = 60) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def allow(self, key: str, clock: Clock) -> tuple[bool, int]:
        now = clock.now().timestamp()
        cutoff = now - self.window_seconds
        with self._lock:
            bucket = self._hits[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                retry_after = max(1, math.ceil((bucket[0] + self.window_seconds) - now))
                return False, retry_after
            bucket.append(now)
            return True, 0
