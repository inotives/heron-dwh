from src.core.login_limiter import LOGIN_MAX_FAILURES, LOGIN_WINDOW_SECONDS, LoginLimiter


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _limiter(clock: Clock, **kwargs) -> LoginLimiter:
    return LoginLimiter(clock=clock, **kwargs)


def test_eleventh_attempt_in_window_is_refused() -> None:
    clock = Clock()
    limiter = _limiter(clock)
    assert all(limiter.try_acquire("a@example.test") for _ in range(LOGIN_MAX_FAILURES))
    assert not limiter.try_acquire("a@example.test")
    assert not limiter.try_acquire("a@example.test")  # every attempt while locked
    assert limiter.try_acquire("b@example.test")  # other emails are not affected


def test_lock_ends_when_oldest_failure_leaves_the_window() -> None:
    clock = Clock()
    limiter = _limiter(clock)
    limiter.try_acquire("a@example.test")
    clock.now += 60
    for _ in range(LOGIN_MAX_FAILURES - 1):
        limiter.try_acquire("a@example.test")
    clock.now += LOGIN_WINDOW_SECONDS - 61
    assert not limiter.try_acquire("a@example.test")
    clock.now += 1  # the first failure is now 15 minutes old
    assert limiter.try_acquire("a@example.test")
    assert not limiter.try_acquire("a@example.test")


def test_locked_attempts_do_not_extend_the_lock() -> None:
    clock = Clock()
    limiter = _limiter(clock)
    for _ in range(LOGIN_MAX_FAILURES):
        limiter.try_acquire("a@example.test")
    for _ in range(5):
        clock.now += 60
        assert not limiter.try_acquire("a@example.test")
    clock.now += LOGIN_WINDOW_SECONDS - 300
    assert limiter.try_acquire("a@example.test")


def test_reset_clears_failures() -> None:
    clock = Clock()
    limiter = _limiter(clock)
    for _ in range(LOGIN_MAX_FAILURES):
        limiter.try_acquire("a@example.test")
    limiter.reset("a@example.test")
    assert len(limiter) == 0
    assert limiter.try_acquire("a@example.test")


def test_memory_is_bounded() -> None:
    clock = Clock()
    limiter = _limiter(clock, max_emails=3)
    for i in range(3):
        limiter.try_acquire(f"{i}@example.test")
    clock.now += LOGIN_WINDOW_SECONDS
    limiter.try_acquire("new@example.test")
    assert len(limiter) == 1  # expired entries are dropped first
    for i in range(10):
        limiter.try_acquire(f"more-{i}@example.test")
    assert len(limiter) == 3  # then the least recently updated email


def test_full_table_evicts_least_recently_updated_email() -> None:
    clock = Clock()
    limiter = _limiter(clock, max_emails=2, max_failures=1)
    assert limiter.try_acquire("old@example.test")
    assert limiter.try_acquire("recent@example.test")
    assert limiter.try_acquire("new@example.test")  # evicts "old"
    assert len(limiter) == 2
    assert not limiter.try_acquire("recent@example.test")
    assert not limiter.try_acquire("new@example.test")
    assert limiter.try_acquire("old@example.test")


def test_full_table_evicts_unlocked_email_before_locked_one() -> None:
    clock = Clock()
    limiter = _limiter(clock, max_emails=3, max_failures=2)
    limiter.try_acquire("locked@example.test")
    limiter.try_acquire("locked@example.test")  # oldest entry, now locked
    limiter.try_acquire("unlocked-1@example.test")
    limiter.try_acquire("unlocked-2@example.test")
    assert limiter.try_acquire("new@example.test")  # evicts "unlocked-1", not "locked"
    assert len(limiter) == 3
    assert not limiter.try_acquire("locked@example.test")
    assert limiter.try_acquire("unlocked-2@example.test")  # still tracked: now locked
    assert not limiter.try_acquire("unlocked-2@example.test")
    assert limiter.try_acquire("unlocked-1@example.test")  # was evicted: a fresh count
    assert len(limiter) == 3
    assert not limiter.try_acquire("locked@example.test")  # "new" was evicted instead


def test_locked_email_is_evicted_only_when_all_are_locked() -> None:
    clock = Clock()
    limiter = _limiter(clock, max_emails=2, max_failures=2)
    for key in ("a@example.test", "b@example.test"):
        limiter.try_acquire(key)
        limiter.try_acquire(key)
    assert limiter.try_acquire("new@example.test")  # all locked: evicts the oldest, "a"
    assert len(limiter) == 2
    assert not limiter.try_acquire("b@example.test")
    assert limiter.try_acquire("a@example.test")


def test_full_table_drops_expired_entries_before_unlocked_ones() -> None:
    clock = Clock()
    limiter = _limiter(clock, max_emails=2)
    limiter.try_acquire("expired@example.test")
    clock.now += LOGIN_WINDOW_SECONDS - 1
    limiter.try_acquire("recent@example.test")
    clock.now += 1  # "expired" leaves the window; "recent" does not
    assert limiter.try_acquire("new@example.test")
    assert len(limiter) == 2
    for _ in range(LOGIN_MAX_FAILURES - 1):
        assert limiter.try_acquire("recent@example.test")
    assert not limiter.try_acquire("recent@example.test")  # its first failure was kept
