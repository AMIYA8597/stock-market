"""Resilience primitives: async circuit breaker and bounded jittered retries.

Used by upstream market-data providers and other external dependencies to
fast-fail during outages, avoid retry storms, and recover automatically once
the dependency becomes healthy again.
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import Any

from app.core.logging import get_logger
from app.core.metrics import record_circuit_breaker_rejection, set_circuit_breaker_metric

logger = get_logger(__name__)


class CircuitState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitOpenError(RuntimeError):
    """Raised immediately when a call is rejected by an open circuit breaker."""

    def __init__(self, name: str, retry_after_seconds: float) -> None:
        self.name = name
        self.retry_after_seconds = max(0.0, retry_after_seconds)
        super().__init__(
            f"Circuit breaker '{name}' is open; retry in {self.retry_after_seconds:.1f}s."
        )


class CircuitBreaker:
    """Async-safe circuit breaker implementing CLOSED -> OPEN -> HALF_OPEN -> CLOSED.

    - Consecutive failures >= ``failure_threshold`` transition CLOSED -> OPEN.
    - While OPEN, calls fail fast with ``CircuitOpenError`` until
      ``recovery_timeout`` seconds elapse.
    - After ``recovery_timeout``, up to ``half_open_max_calls`` probe calls are
      allowed through in HALF_OPEN. Success closes the circuit; failure reopens
      it immediately.
    """

    def __init__(
        self,
        name: str,
        *,
        failure_threshold: int = 5,
        recovery_timeout: float = 30.0,
        half_open_max_calls: int = 1,
        expected_exceptions: tuple[type[BaseException], ...] = (Exception,),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = name
        self.failure_threshold = max(1, failure_threshold)
        self.recovery_timeout = max(0.1, recovery_timeout)
        self.half_open_max_calls = max(1, half_open_max_calls)
        self.expected_exceptions = expected_exceptions
        self._clock = clock

        self._state: CircuitState = CircuitState.CLOSED
        self._failure_count: int = 0
        self._success_count: int = 0
        self._total_failures: int = 0
        self._total_rejections: int = 0
        self._opened_at: float | None = None
        self._last_error: str | None = None
        self._half_open_in_flight: int = 0
        self._lock = asyncio.Lock()

        set_circuit_breaker_metric(self.name, self._state.value, transitioned=False)

    @property
    def state(self) -> CircuitState:
        """Current effective state (promotes OPEN -> HALF_OPEN lazily when due)."""
        if (
            self._state is CircuitState.OPEN
            and self._opened_at is not None
            and (self._clock() - self._opened_at) >= self.recovery_timeout
        ):
            return CircuitState.HALF_OPEN
        return self._state

    def _transition(self, target: CircuitState, *, reason: str = "") -> None:
        prev = self._state
        self._state = target
        if target is CircuitState.OPEN:
            self._opened_at = self._clock()
            self._half_open_in_flight = 0
        elif target is CircuitState.CLOSED:
            self._failure_count = 0
            self._opened_at = None
            self._half_open_in_flight = 0
        if prev is not target:
            set_circuit_breaker_metric(self.name, target.value, transitioned=True)
            logger.warning(
                "circuit_breaker_transition",
                breaker=self.name,
                from_state=prev.value,
                to_state=target.value,
                reason=reason,
                failure_count=self._failure_count,
            )

    async def call[T](self, fn: Callable[[], Awaitable[T]]) -> T:
        """Execute ``fn()`` under circuit breaker protection."""
        async with self._lock:
            now = self._clock()
            if self._state is CircuitState.OPEN:
                elapsed = now - (self._opened_at or now)
                if elapsed >= self.recovery_timeout:
                    self._transition(CircuitState.HALF_OPEN, reason="recovery_timeout_elapsed")
                else:
                    self._total_rejections += 1
                    record_circuit_breaker_rejection(self.name)
                    raise CircuitOpenError(self.name, self.recovery_timeout - elapsed)

            if self._state is CircuitState.HALF_OPEN:
                if self._half_open_in_flight >= self.half_open_max_calls:
                    self._total_rejections += 1
                    record_circuit_breaker_rejection(self.name)
                    raise CircuitOpenError(self.name, 1.0)
                self._half_open_in_flight += 1
                is_probe = True
            else:
                is_probe = False

        try:
            result = await fn()
        except BaseException as exc:
            if isinstance(exc, self.expected_exceptions):
                await self._on_failure(exc, is_probe=is_probe)
            else:
                if is_probe:
                    async with self._lock:
                        self._half_open_in_flight = max(0, self._half_open_in_flight - 1)
            raise

        await self._on_success(is_probe=is_probe)
        return result

    async def _on_success(self, *, is_probe: bool) -> None:
        async with self._lock:
            self._success_count += 1
            if is_probe:
                self._half_open_in_flight = max(0, self._half_open_in_flight - 1)
            if self._state in (CircuitState.HALF_OPEN, CircuitState.OPEN):
                self._transition(CircuitState.CLOSED, reason="probe_succeeded")
            else:
                self._failure_count = 0

    async def _on_failure(self, exc: BaseException, *, is_probe: bool) -> None:
        async with self._lock:
            self._failure_count += 1
            self._total_failures += 1
            self._last_error = f"{type(exc).__name__}: {exc}"[:240]
            if is_probe:
                self._half_open_in_flight = max(0, self._half_open_in_flight - 1)
                self._transition(CircuitState.OPEN, reason="probe_failed")
            elif (
                self._state is CircuitState.CLOSED
                and self._failure_count >= self.failure_threshold
            ):
                self._transition(CircuitState.OPEN, reason="failure_threshold_reached")

    def reset(self) -> None:
        """Manually close the circuit and clear consecutive failure counters."""
        self._transition(CircuitState.CLOSED, reason="manual_reset")
        self._last_error = None

    def snapshot(self) -> dict[str, Any]:
        """Return JSON-serializable state snapshot for /health and diagnostics."""
        now = self._clock()
        retry_after = 0.0
        if self._state is CircuitState.OPEN and self._opened_at is not None:
            retry_after = max(0.0, self.recovery_timeout - (now - self._opened_at))
        return {
            "name": self.name,
            "state": self.state.value,
            "failure_count": self._failure_count,
            "failure_threshold": self.failure_threshold,
            "total_failures": self._total_failures,
            "total_rejections": self._total_rejections,
            "success_count": self._success_count,
            "retry_after_seconds": round(retry_after, 2),
            "last_error": self._last_error,
        }


class CircuitBreakerRegistry:
    """Process-wide registry of named circuit breakers."""

    def __init__(self) -> None:
        self._breakers: dict[str, CircuitBreaker] = {}

    def get_or_create(
        self,
        name: str,
        *,
        failure_threshold: int = 5,
        recovery_timeout: float = 30.0,
        half_open_max_calls: int = 1,
        expected_exceptions: tuple[type[BaseException], ...] = (Exception,),
    ) -> CircuitBreaker:
        breaker = self._breakers.get(name)
        if breaker is None:
            breaker = CircuitBreaker(
                name,
                failure_threshold=failure_threshold,
                recovery_timeout=recovery_timeout,
                half_open_max_calls=half_open_max_calls,
                expected_exceptions=expected_exceptions,
            )
            self._breakers[name] = breaker
        return breaker

    def snapshots(self) -> dict[str, dict[str, Any]]:
        return {name: b.snapshot() for name, b in sorted(self._breakers.items())}

    def reset_all(self) -> None:
        for breaker in self._breakers.values():
            breaker.reset()

    def clear(self) -> None:
        self._breakers.clear()


circuit_breakers = CircuitBreakerRegistry()


async def retry_async[T](
    fn: Callable[[], Awaitable[T]],
    *,
    max_attempts: int = 3,
    base_delay: float = 0.25,
    max_delay: float = 4.0,
    jitter: float = 0.25,
    retryable: Callable[[BaseException], bool] | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> T:
    """Run an async operation with bounded exponential backoff and jitter.

    ``max_attempts`` includes the initial call. Non-retryable exceptions
    propagate immediately without sleeping.
    """
    attempts = max(1, max_attempts)
    last_exc: BaseException | None = None
    for attempt in range(1, attempts + 1):
        try:
            return await fn()
        except asyncio.CancelledError:
            raise
        except BaseException as exc:
            last_exc = exc
            can_retry = attempt < attempts and (retryable(exc) if retryable else True)
            if not can_retry:
                raise
            delay = min(max_delay, base_delay * (2 ** (attempt - 1)))
            if jitter > 0:
                delay += random.uniform(0.0, delay * jitter)
            await sleep(delay)
    assert last_exc is not None
    raise last_exc
