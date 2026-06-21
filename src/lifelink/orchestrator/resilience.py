"""Timeout / bounded-retry resilience helpers (Issue 023).

Every awaited ``ctx.send`` that expects a reply must have a timeout, a bounded
retry count, and a graceful fallback so a silent/slow agent never hangs the
flow. The networked negotiation bus runner
(:func:`agents.negotiation_protocol.run_negotiation_over_bus`) already applies
this pattern via its interval-poll + grace window + overall timeout. This
module factors the policy into a reusable, offline-testable utility so the same
discipline is applied consistently to any blocking call (networked or in-process)
that may fail or stall.

The helpers are deliberately synchronous and dependency-free so they can be unit
tested without uAgents or a network.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TypeVar

T = TypeVar("T")


@dataclass(frozen=True)
class RetryPolicy:
    """Bounded retry + timeout policy for a blocking call.

    Attributes
    ----------
    timeout
        Overall wall-clock budget in seconds. Once elapsed the call stops
        retrying and ``fallback`` is returned.
    max_retries
        Maximum number of retries after the first attempt (0 = try once, no
        retry). Bounded so a flaky endpoint cannot loop forever.
    backoff
        Seconds to sleep between retries (linear; kept simple and deterministic).
    retry_on
        Exception type that triggers a retry. Other exceptions propagate
        immediately (a programming error should not be silently retried).
    """

    timeout: float = 15.0
    max_retries: int = 3
    backoff: float = 0.5
    retry_on: type[Exception] = TimeoutError

    def __post_init__(self) -> None:
        if self.timeout <= 0:
            raise ValueError("timeout must be > 0")
        if self.max_retries < 0:
            raise ValueError("max_retries must be >= 0")
        if self.backoff < 0:
            raise ValueError("backoff must be >= 0")


def call_with_retry(
    fn: Callable[[], T],
    policy: RetryPolicy,
    *,
    fallback: T | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> tuple[T | None, str | None]:
    """Call ``fn`` with a bounded retry + timeout policy.

    Returns a ``(result, reason)`` tuple:
    * on success — ``(result, None)``;
    * on exhaustion / timeout — ``(fallback, reason)`` where ``reason`` describes
      why the call gave up (never raises — the caller degrades gracefully).

    ``fn`` is retried when it raises ``policy.retry_on``. A non-retry exception
    propagates immediately. ``sleep`` and ``clock`` are injectable so the helper
    is fully deterministic in tests (no real wall-clock waiting).
    """
    deadline = clock() + policy.timeout
    last_reason: str | None = None
    for attempt in range(policy.max_retries + 1):
        try:
            return fn(), None
        except policy.retry_on as exc:
            last_reason = f"{type(exc).__name__}: {exc}"
            if clock() >= deadline or attempt == policy.max_retries:
                break
            sleep(policy.backoff)
    return fallback, last_reason or "retry budget exhausted"
