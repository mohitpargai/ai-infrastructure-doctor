from __future__ import annotations

import asyncio
import time
from collections import deque


class SlidingWindowLimiter:
    """In-process sliding-window limiter.

    This is intentionally simple and per-process. Multi-replica deployments need a
    shared store (e.g. Redis) for correct global limits; see docs/SECURITY.md.
    """

    def __init__(self, limit: int, window_seconds: float, *, max_keys: int = 10_000):
        self.limit = max(1, limit)
        self.window = max(1.0, window_seconds)
        self.max_keys = max_keys
        self._events: dict[str, deque[float]] = {}
        self._lock = asyncio.Lock()

    async def hit(self, key: str) -> tuple[bool, int]:
        now = time.monotonic()
        cutoff = now - self.window
        async with self._lock:
            if len(self._events) > self.max_keys:
                self._prune(cutoff)
            bucket = self._events.setdefault(key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.limit:
                retry_after = max(1, int(self.window - (now - bucket[0])))
                return False, retry_after
            bucket.append(now)
            return True, 0

    async def blocked_for(self, key: str) -> int:
        """Return retry-after seconds if the key is currently over budget."""
        now = time.monotonic()
        cutoff = now - self.window
        async with self._lock:
            bucket = self._events.get(key)
            if not bucket:
                return 0
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.limit:
                return max(1, int(self.window - (now - bucket[0])))
            return 0

    def _prune(self, cutoff: float) -> None:
        empty: list[str] = []
        for key, bucket in self._events.items():
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if not bucket:
                empty.append(key)
        for key in empty:
            self._events.pop(key, None)

    def reset(self) -> None:
        self._events.clear()
