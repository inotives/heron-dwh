"""In-process login limiter (IP-0002 "Login rate limit").

Counts failed password checks per normalized email: after 10 failures within
15 minutes, every further attempt is refused until the oldest of those
failures is 15 minutes old. It relies on the single backend worker (D8) and
resets on restart.

An attempt is counted when it starts, before the password check, so
concurrent attempts cannot pass the limit together. A successful check
clears the email's failures.

Memory is bounded: each email keeps at most ``max_failures`` timestamps, and
at most ``max_emails`` emails are tracked. When the table is full, expired
entries are dropped first, then the least recently updated unlocked email. A
locked email is evicted only when every tracked email is locked, so a flood
of new emails cannot easily lift a lock.
"""

import time
from collections import OrderedDict, deque
from collections.abc import Callable
from typing import Final

LOGIN_MAX_FAILURES: Final = 10
LOGIN_WINDOW_SECONDS: Final = 15 * 60
LOGIN_MAX_TRACKED_EMAILS: Final = 10_000


class LoginLimiter:
    def __init__(
        self,
        *,
        max_failures: int = LOGIN_MAX_FAILURES,
        window_seconds: float = LOGIN_WINDOW_SECONDS,
        max_emails: int = LOGIN_MAX_TRACKED_EMAILS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max_failures = max_failures
        self._window = window_seconds
        self._max_emails = max_emails
        self._clock = clock
        self._failures: OrderedDict[str, deque[float]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._failures)

    def _recent(self, key: str, now: float) -> deque[float] | None:
        failures = self._failures.get(key)
        if failures is None:
            return None
        while failures and now - failures[0] >= self._window:
            failures.popleft()
        if not failures:
            del self._failures[key]
            return None
        return failures

    def try_acquire(self, key: str) -> bool:
        """Count one attempt for ``key``; return False if ``key`` is locked."""
        now = self._clock()
        failures = self._recent(key, now)
        if failures is not None and len(failures) >= self._max_failures:
            return False
        if failures is None:
            self._make_room(now)
            failures = deque(maxlen=self._max_failures)
            self._failures[key] = failures
        failures.append(now)
        self._failures.move_to_end(key)
        return True

    def reset(self, key: str) -> None:
        """Forget the failures of ``key`` after a successful password check."""
        self._failures.pop(key, None)

    def _make_room(self, now: float) -> None:
        if len(self._failures) < self._max_emails:
            return
        for key in [k for k, v in self._failures.items() if now - v[-1] >= self._window]:
            del self._failures[key]
        excess = len(self._failures) - self._max_emails + 1
        if excess <= 0:
            return
        # Oldest first, unlocked before locked.
        unlocked = [k for k, v in self._failures.items() if not self._is_locked(v, now)]
        for key in unlocked[:excess]:
            del self._failures[key]
        while len(self._failures) >= self._max_emails:
            self._failures.popitem(last=False)

    def _is_locked(self, failures: deque[float], now: float) -> bool:
        recent = sum(1 for t in failures if now - t < self._window)
        return recent >= self._max_failures
