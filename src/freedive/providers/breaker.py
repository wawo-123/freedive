"""Provider circuit breaker with per-error cooldowns (inspired by Skydive-CUA resilient_vision)."""
from __future__ import annotations

import threading
import time


class ProviderCircuitBreaker:
    """Tracks transient provider failures (429 / timeout / 5xx) and cools down unhealthy routes."""

    def __init__(self, *, failure_threshold: int = 2, cooldown_s: float = 45.0, rate_limit_cooldown_s: float = 60.0) -> None:
        self.failure_threshold = max(1, int(failure_threshold))
        self.cooldown_s = float(cooldown_s)
        self.rate_limit_cooldown_s = float(rate_limit_cooldown_s)
        self._lock = threading.Lock()
        self._failures: dict[str, int] = {}
        self._cool_until: dict[str, float] = {}

    def is_cooling(self, route: str, *, now: float | None = None) -> bool:
        t = time.monotonic() if now is None else float(now)
        with self._lock:
            return t < self._cool_until.get(route, 0.0)

    def record_ok(self, route: str) -> None:
        with self._lock:
            self._failures.pop(route, None)
            self._cool_until.pop(route, None)

    def record_error(self, route: str, *, status: int | None = None, now: float | None = None) -> float:
        """Record a failure and return the cooldown deadline (0.0 if not cooling)."""
        t = time.monotonic() if now is None else float(now)
        with self._lock:
            # Rate limits / quota exhaustion trip immediately.
            if status in (429, 402):
                until = t + self.rate_limit_cooldown_s
                self._cool_until[route] = until
                self._failures[route] = self.failure_threshold
                return until
            count = self._failures.get(route, 0) + 1
            self._failures[route] = count
            if count >= self.failure_threshold:
                until = t + self.cooldown_s
                self._cool_until[route] = until
                return until
            return 0.0

    def pick_available(self, routes: list[str], *, now: float | None = None) -> str | None:
        """Return the first non-cooling route, or the earliest-recovering fallback if all are cooling."""
        if not routes:
            return None
        t = time.monotonic() if now is None else float(now)
        with self._lock:
            for r in routes:
                if t >= self._cool_until.get(r, 0.0):
                    return r
            return min(routes, key=lambda r: self._cool_until.get(r, 0.0))
