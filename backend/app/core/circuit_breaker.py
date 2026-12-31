"""Unified thread-safe & async-safe circuit breaker, registry, and retry helpers.

Single canonical circuit breaker implementation used by HTTP providers,
``ProviderManager``, auth, email, payment, news, and LLM integrations.
All breakers share ONE process-wide registry so health probes and metrics
never see split-brain state.
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import random
import threading
import time
from collections.abc import Awaitable, Callable
from enum import StrEnum
from typing import Any

logger = logging.getLogger(__name__)


class CircuitState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitOpenError(RuntimeError):
    """Raised when a call is short-circuited because its upstream breaker is open."""

    def __init__(self, name: str, retry_after_seconds: float) -> None:
        self.name = name
        self.retry_after_seconds = max(0.0, retry_after_seconds)
        super().__init__(
            f"Circuit breaker '{name}' is open (retry after {self.retry_after_seconds:.1f}s)"
        )


def is_trip_worthy_http_status(status_code: int) -> bool:
    """Return True when an HTTP status signals upstream trouble (429 or 5xx)."""
    return status_code == 429 or status_code >= 500


def _update_metric(name: str, state: str, *, transitioned: bool = False) -> None:
    try:
        from app.core.metrics import set_circuit_breaker_metric

        set_circuit_breaker_metric(name, state, transitioned=transitioned)
    except Exception:
        pass


def _record_rejection(name: str) -> None:
    try:
        from app.core.metrics import record_circuit_breaker_rejection

        record_circuit_breaker_rejection(name)
    except Exception:
        pass


def _settings_defaults() -> tuple[int, float]:
    try:
        from app.core.config import get_settings

        s = get_settings()
        return (
            int(getattr(s, "CIRCUIT_BREAKER_FAILURE_THRESHOLD", 5)),
            float(getattr(s, "CIRCUIT_BREAKER_RECOVERY_SECONDS", 30.0)),
        )
    except Exception:
        return 5, 30.0


class CircuitBreaker:
    """Three-state circuit breaker supporting both sync and async callers."""

    def __init__(
        self,
        name: str,
        *,
        failure_threshold: int = 5,
        recovery_timeout_seconds: float | None = None,
        recovery_timeout: float | None = None,
        half_open_max_calls: int = 1,
        expected_exceptions: tuple[type[BaseException], ...] = (Exception,),
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        resolved_recovery = (
            recovery_timeout_seconds
            if recovery_timeout_seconds is not None
            else (recovery_timeout if recovery_timeout is not None else 30.0)
        )
        self.name = name
        self.failure_threshold = max(1, failure_threshold)
        self.recovery_timeout_seconds = max(0.1, float(resolved_recovery))
        self.recovery_timeout = self.recovery_timeout_seconds
        self.half_open_max_calls = max(1, half_open_max_calls)
        self.expected_exceptions = expected_exceptions
        self._clock = clock
        self._lock = threading.Lock()
        self._async_reset_lock: asyncio.Lock | None = None
        self._async_reset_loop: asyncio.AbstractEventLoop | None = None
        self._state = CircuitState.CLOSED
        self._failure_count = 0
        self._success_count = 0
        self._total_failures = 0
        self._total_rejections = 0
        self._opened_at: float = 0.0
        self._last_error: str | None = None
        self._half_open_in_flight = 0
        _update_metric(self.name, self._state.value, transitioned=False)

    def _get_async_reset_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._async_reset_lock is None or self._async_reset_loop is not loop:
            self._async_reset_lock = asyncio.Lock()
            self._async_reset_loop = loop
        return self._async_reset_lock

    @property
    def state(self) -> CircuitState:
        with self._lock:
            self._maybe_transition_to_half_open(self._clock())
            return self._state

    def _transition_locked(self, target: CircuitState, *, now: float, reason: str = "") -> None:
        prev = self._state
        self._state = target
        if target is CircuitState.OPEN:
            self._opened_at = now
            self._half_open_in_flight = 0
        elif target is CircuitState.CLOSED:
            self._failure_count = 0
            self._opened_at = 0.0
            self._half_open_in_flight = 0
        elif target is CircuitState.HALF_OPEN:
            self._half_open_in_flight = 0
        if prev is not target:
            _update_metric(self.name, target.value, transitioned=True)
            logger.warning(
                "circuit_breaker_transition breaker=%s from=%s to=%s reason=%s failures=%d",
                self.name,
                prev.value,
                target.value,
                reason,
                self._failure_count,
            )

    def _maybe_transition_to_half_open(self, now: float) -> None:
        if (
            self._state is CircuitState.OPEN
            and (now - self._opened_at) >= self.recovery_timeout_seconds
        ):
            self._transition_locked(
                CircuitState.HALF_OPEN, now=now, reason="recovery_timeout_elapsed"
            )

    def allow_request(self) -> bool:
        """Return True if a call is allowed through the breaker right now."""
        now = self._clock()
        with self._lock:
            self._maybe_transition_to_half_open(now)
            if self._state is CircuitState.CLOSED:
                return True
            if self._state is CircuitState.HALF_OPEN:
                if self._half_open_in_flight < self.half_open_max_calls:
                    self._half_open_in_flight += 1
                    return True
                self._total_rejections += 1
                _record_rejection(self.name)
                return False
            self._total_rejections += 1
            _record_rejection(self.name)
            return False

    def ensure_allowed(self) -> None:
        """Raise ``CircuitOpenError`` if the breaker is currently blocking calls."""
        now = self._clock()
        with self._lock:
            self._maybe_transition_to_half_open(now)
            if self._state is CircuitState.CLOSED:
                return
            if self._state is CircuitState.HALF_OPEN:
                if self._half_open_in_flight < self.half_open_max_calls:
                    self._half_open_in_flight += 1
                    return
                self._total_rejections += 1
                _record_rejection(self.name)
                raise CircuitOpenError(self.name, 1.0)
            remaining = max(0.0, self.recovery_timeout_seconds - (now - self._opened_at))
            self._total_rejections += 1
            _record_rejection(self.name)
            raise CircuitOpenError(self.name, remaining)

    async def call[T](self, fn: Callable[[], Awaitable[T]]) -> T:
        """Execute an async callable under circuit breaker protection."""
        self.ensure_allowed()
        try:
            result = await fn()
        except BaseException as exc:
            if isinstance(exc, self.expected_exceptions):
                self.record_failure(exc)
            else:
                self.release_probe()
            raise
        self.record_success()
        return result

    def record_success(self) -> None:
        now = self._clock()
        with self._lock:
            self._success_count += 1
            if self._state is CircuitState.HALF_OPEN or self._state is CircuitState.OPEN:
                self._transition_locked(CircuitState.CLOSED, now=now, reason="probe_succeeded")
            else:
                self._failure_count = 0
                self._half_open_in_flight = 0

    def record_failure(self, exc: BaseException | str | None = None) -> None:
        now = self._clock()
        with self._lock:
            self._total_failures += 1
            if exc is not None:
                msg = f"{type(exc).__name__}: {exc}" if isinstance(exc, BaseException) else str(exc)
                self._last_error = msg[:240]
            if self._state is CircuitState.HALF_OPEN:
                self._transition_locked(CircuitState.OPEN, now=now, reason="probe_failed")
                return
            self._failure_count += 1
            if (
                self._state is CircuitState.CLOSED
                and self._failure_count >= self.failure_threshold
            ):
                self._transition_locked(
                    CircuitState.OPEN, now=now, reason="failure_threshold_reached"
                )

    def release_probe(self) -> None:
        """Release a HALF_OPEN probe slot without recording success or failure."""
        with self._lock:
            if self._half_open_in_flight > 0:
                self._half_open_in_flight -= 1

    def reset(self) -> None:
        """Thread-safely close the breaker and clear failure counters."""
        with self._lock:
            self._transition_locked(CircuitState.CLOSED, now=self._clock(), reason="manual_reset")
            self._last_error = None

    async def areset(self) -> None:
        """Async-safe reset guarded by a per-loop ``asyncio.Lock`` and thread lock."""
        async with self._get_async_reset_lock():
            self.reset()

    def snapshot(self) -> dict[str, Any]:
        """Return JSON-serializable state snapshot for ``/health`` and diagnostics."""
        now = self._clock()
        with self._lock:
            self._maybe_transition_to_half_open(now)
            retry_after = 0.0
            if self._state is CircuitState.OPEN:
                retry_after = max(0.0, self.recovery_timeout_seconds - (now - self._opened_at))
            return {
                "name": self.name,
                "state": self._state.value,
                "failure_count": self._failure_count,
                "failure_threshold": self.failure_threshold,
                "total_failures": self._total_failures,
                "total_rejections": self._total_rejections,
                "success_count": self._success_count,
                "retry_after_seconds": round(retry_after, 2),
                "last_error": self._last_error,
            }


_REGISTRY_LOCK = threading.Lock()
_REGISTRY: dict[str, CircuitBreaker] = {}


def get_circuit_breaker(
    name: str,
    *,
    failure_threshold: int | None = None,
    recovery_timeout_seconds: float | None = None,
    recovery_timeout: float | None = None,
    half_open_max_calls: int = 1,
    expected_exceptions: tuple[type[BaseException], ...] = (Exception,),
) -> CircuitBreaker:
    """Get or create a named process-wide circuit breaker in the single canonical registry."""
    resolved_recovery = (
        recovery_timeout_seconds if recovery_timeout_seconds is not None else recovery_timeout
    )
    with _REGISTRY_LOCK:
        breaker = _REGISTRY.get(name)
        if breaker is None:
            default_threshold, default_recovery = _settings_defaults()
            breaker = CircuitBreaker(
                name,
                failure_threshold=default_threshold
                if failure_threshold is None
                else failure_threshold,
                recovery_timeout_seconds=default_recovery
                if resolved_recovery is None
                else resolved_recovery,
                half_open_max_calls=half_open_max_calls,
                expected_exceptions=expected_exceptions,
            )
            _REGISTRY[name] = breaker
        return breaker


class CircuitBreakerRegistry:
    """Compatibility facade backed by the single canonical module registry."""

    def get_or_create(
        self,
        name: str,
        *,
        failure_threshold: int | None = None,
        recovery_timeout: float | None = None,
        recovery_timeout_seconds: float | None = None,
        half_open_max_calls: int = 1,
        expected_exceptions: tuple[type[BaseException], ...] = (Exception,),
    ) -> CircuitBreaker:
        return get_circuit_breaker(
            name,
            failure_threshold=failure_threshold,
            recovery_timeout_seconds=recovery_timeout_seconds,
            recovery_timeout=recovery_timeout,
            half_open_max_calls=half_open_max_calls,
            expected_exceptions=expected_exceptions,
        )

    def snapshots(self) -> dict[str, dict[str, Any]]:
        return breaker_snapshots()

    def reset_all(self) -> None:
        reset_all_breakers()

    async def areset_all(self) -> None:
        with _REGISTRY_LOCK:
            breakers = list(_REGISTRY.values())
        for breaker in breakers:
            await breaker.areset()

    def clear(self) -> None:
        clear_breakers()


circuit_breakers = CircuitBreakerRegistry()


def call_with_breaker[T](
    name: str,
    fn: Callable[[], T],
    *,
    fallback: Callable[[], T] | None = None,
    failure_threshold: int | None = None,
    recovery_timeout_seconds: float | None = None,
    expected_exceptions: tuple[type[BaseException], ...] = (Exception,),
) -> T:
    """Execute a sync callable under a named circuit breaker with optional fallback."""
    breaker = get_circuit_breaker(
        name,
        failure_threshold=failure_threshold,
        recovery_timeout_seconds=recovery_timeout_seconds,
    )
    try:
        breaker.ensure_allowed()
    except CircuitOpenError:
        if fallback is not None:
            return fallback()
        raise
    try:
        result = fn()
    except BaseException as exc:
        if isinstance(exc, expected_exceptions):
            breaker.record_failure(exc)
        else:
            breaker.release_probe()
        if fallback is not None and isinstance(exc, expected_exceptions):
            return fallback()
        raise
    breaker.record_success()
    return result


async def async_call_with_breaker[T](
    name: str,
    fn: Callable[[], Awaitable[T]],
    *,
    fallback: Callable[[], T | Awaitable[T]] | None = None,
    failure_threshold: int | None = None,
    recovery_timeout_seconds: float | None = None,
    expected_exceptions: tuple[type[BaseException], ...] = (Exception,),
) -> T:
    """Execute an async callable under a named circuit breaker with optional fallback."""
    breaker = get_circuit_breaker(
        name,
        failure_threshold=failure_threshold,
        recovery_timeout_seconds=recovery_timeout_seconds,
    )
    try:
        breaker.ensure_allowed()
    except CircuitOpenError:
        if fallback is not None:
            res = fallback()
            return await res if inspect.isawaitable(res) else res
        raise
    try:
        result = await fn()
    except BaseException as exc:
        if isinstance(exc, expected_exceptions):
            breaker.record_failure(exc)
        else:
            breaker.release_probe()
        if fallback is not None and isinstance(exc, expected_exceptions):
            res = fallback()
            return await res if inspect.isawaitable(res) else res
        raise
    breaker.record_success()
    return result


def breaker_snapshots() -> dict[str, dict[str, Any]]:
    """Return snapshots of all breakers registered in the canonical registry."""
    with _REGISTRY_LOCK:
        items = list(_REGISTRY.items())
    return {name: breaker.snapshot() for name, breaker in sorted(items)}


def all_breaker_snapshots() -> dict[str, dict[str, Any]]:
    """Return snapshots of all breakers from the single canonical registry."""
    return breaker_snapshots()


def reset_all_breakers() -> None:
    """Reset all breakers in the canonical registry."""
    with _REGISTRY_LOCK:
        breakers = list(_REGISTRY.values())
    for breaker in breakers:
        breaker.reset()


def clear_breakers() -> None:
    """Remove all breakers from the canonical registry (intended for tests)."""
    with _REGISTRY_LOCK:
        _REGISTRY.clear()


def exponential_backoff_with_jitter(
    attempt: int,
    *,
    base_seconds: float = 0.5,
    cap_seconds: float = 30.0,
) -> float:
    """Full-jitter exponential backoff delay (seconds) to avoid synchronized retry waves."""
    raw = min(cap_seconds, base_seconds * (2 ** max(0, attempt)))
    return random.uniform(raw * 0.25, raw)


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
    """Run an async operation with bounded exponential backoff and jitter."""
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
