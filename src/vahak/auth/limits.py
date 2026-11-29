"""In-memory limits. The server is one process; a restart clears them.

The numbers are the proposals in the auth doc, plus login limits it left open.
"""

import time
from collections import defaultdict, deque


class SlidingWindow:
    def __init__(self, limit: int, window_s: float, clock=time.monotonic) -> None:
        self.limit, self.window_s, self._clock = limit, window_s, clock
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def _trim(self, key: str) -> deque[float]:
        hits, cutoff = self._hits[key], self._clock() - self.window_s
        while hits and hits[0] <= cutoff:
            hits.popleft()
        return hits

    def retry_after(self, key: str) -> int:
        """0 if another hit is allowed, otherwise the seconds to wait."""
        hits = self._trim(key)
        if len(hits) < self.limit:
            return 0
        return max(1, int(hits[0] + self.window_s - self._clock()) + 1)

    def add(self, key: str) -> None:
        self._trim(key).append(self._clock())

    def take(self, key: str) -> int:
        wait = self.retry_after(key)
        if not wait:
            self.add(key)
        return wait

    def refund(self, key: str) -> None:
        """Take back the latest hit."""
        if self._hits.get(key):
            self._hits[key].pop()

    def count(self, key: str) -> int:
        return len(self._trim(key))

    def reset(self, key: str) -> None:
        self._hits.pop(key, None)

    def prune(self) -> None:
        for key in list(self._hits):
            if not self._trim(key):
                del self._hits[key]


class GuessLimiter:
    """10 wrong guesses in 10 minutes, then blocked for a time that doubles."""

    def __init__(
        self, limit=10, window_s=600, first_block_s=60, max_block_s=3600, clock=time.monotonic
    ) -> None:
        self._failures = SlidingWindow(limit, window_s, clock)
        self._first, self._max, self._clock = first_block_s, max_block_s, clock
        self._blocked: dict[str, tuple[float, int]] = {}
        self._judging: dict[str, int] = defaultdict(int)

    def claim(self, key: str) -> int:
        """Take a turn at guessing: 0, or the seconds to wait. Pair it with release().

        No more guesses can be in progress than could fail before the block begins.
        """
        wait = self.retry_after(key)
        if wait:
            return wait
        blocked_before = key in self._blocked
        room = 1 if blocked_before else self._failures.limit - self._failures.count(key)
        if self._judging[key] >= room:
            return 1
        self._judging[key] += 1
        return 0

    def release(self, key: str) -> None:
        self._judging[key] -= 1
        if self._judging[key] <= 0:
            del self._judging[key]

    def retry_after(self, key: str) -> int:
        until, _ = self._blocked.get(key, (0.0, 0))
        remaining = until - self._clock()
        return int(remaining) + 1 if remaining > 0 else 0

    def failure(self, key: str) -> None:
        self._failures.add(key)
        _, previous = self._blocked.get(key, (0.0, 0))
        # After a first block, one more wrong guess is enough for the next one.
        if previous or self._failures.retry_after(key):
            block = min(self._max, previous * 2 or self._first)
            self._blocked[key] = (self._clock() + block, block)

    def prune(self) -> None:
        self._failures.prune()
        for key, (until, _) in list(self._blocked.items()):
            if self._clock() - until > self._max:
                del self._blocked[key]


class Limits:
    def __init__(self) -> None:
        self.login_account = SlidingWindow(10, 900)
        self.login_ip = SlidingWindow(30, 900)
        self.pairing_guess = GuessLimiter()
        self.pairing_request = SlidingWindow(5, 3600)
        self.bad_token = SlidingWindow(30, 600)
        self.device_calls = SlidingWindow(600, 60)

    def prune(self) -> None:
        for limiter in vars(self).values():
            limiter.prune()
