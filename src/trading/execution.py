"""Execution quality helpers: slippage model, retry budget, latency tracking.

Pure where possible: `slippage_pct`, `retry_allowed`, `latency_ms` take numbers
and return numbers, so they can be verified offline without a wallet, RPC or
the bot. The trader feeds them real pool state and timing measurements.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field
from time import monotonic


def slippage_pct(
    pool_sol: float,
    pool_tokens: float,
    trade_sol: float,
    *,
    fee_rate: float = 0.0125,
) -> float:
    """Price impact % of a buy on a constant-product bonding curve.

    Uses the same constant-product math as pump.fun: k = pool_sol * pool_tokens.
    Returns the fraction (0.05 = 5%) by which the average fill price exceeds
    the spot price, including the pool fee on the input.
    """
    if pool_sol <= 0 or pool_tokens <= 0 or trade_sol <= 0:
        return 0.0
    after_fee = trade_sol * (1 - fee_rate)
    k = pool_sol * pool_tokens
    tokens_out = pool_tokens - k / (pool_sol + after_fee)
    if tokens_out <= 0:
        return 0.0
    avg_price = trade_sol / tokens_out
    spot_price = pool_sol / pool_tokens
    if spot_price <= 0:
        return 0.0
    return (avg_price / spot_price) - 1.0


def max_size_for_impact(
    pool_sol: float,
    pool_tokens: float,
    max_impact: float,
    *,
    fee_rate: float = 0.0125,
    iterations: int = 60,
) -> float:
    """Largest buy whose constant-product impact stays at or below `max_impact`.

    The impact rises monotonically with the input, so a bisection on the trade
    size answers exactly. Returns 0.0 when the pool is unusable or the cap is
    not positive, and a size beyond the pool is never returned.
    """
    if (
        pool_sol <= 0
        or pool_tokens <= 0
        or max_impact <= 0
        or max_impact >= 1
        or not all(math.isfinite(value) for value in (pool_sol, pool_tokens, max_impact))
    ):
        return 0.0
    if slippage_pct(pool_sol, pool_tokens, 1e-12, fee_rate=fee_rate) > max_impact:
        return 0.0
    low, high = 0.0, pool_sol
    if slippage_pct(pool_sol, pool_tokens, high, fee_rate=fee_rate) <= max_impact:
        return high
    for _ in range(iterations):
        mid = (low + high) / 2.0
        if slippage_pct(pool_sol, pool_tokens, mid, fee_rate=fee_rate) <= max_impact:
            low = mid
        else:
            high = mid
    return low


def retry_allowed(
    attempt: int,
    max_attempts: int,
    elapsed_seconds: float,
    max_seconds: float,
) -> bool:
    """Whether another retry is allowed given attempt count and wall-time budget.

    Both limits are inclusive: attempt == max_attempts means no more retries.
    """
    if max_attempts < 1:
        return False
    if attempt >= max_attempts:
        return False
    if max_seconds > 0 and elapsed_seconds >= max_seconds:
        return False
    return True


@dataclass
class LatencyTracker:
    """Measure detect -> fill latency for a single trade.

    Call `mark_detect()` when the listener fires, `mark_fill()` when the
    transaction is confirmed. `latency_ms()` returns the measured latency or
    None if either mark is missing.
    """

    _detect_at: float | None = None
    _fill_at: float | None = None
    _clock: Callable[[], float] = field(default=monotonic, repr=False)

    def mark_detect(self) -> None:
        self._detect_at = self._clock()

    def mark_fill(self) -> None:
        self._fill_at = self._clock()

    def latency_ms(self) -> float | None:
        if self._detect_at is None or self._fill_at is None:
            return None
        return (self._fill_at - self._detect_at) * 1000.0

    def reset(self) -> None:
        self._detect_at = None
        self._fill_at = None


@dataclass
class ExecutionBudget:
    """A retry budget: max attempts + max wall seconds.

    `consume()` returns True if the attempt is allowed, False otherwise.
    Tracks attempts and elapsed time internally.
    """

    max_attempts: int = 3
    max_seconds: float = 30.0
    _attempts: int = 0
    _start: float | None = None
    _clock: Callable[[], float] = field(default=monotonic, repr=False)

    def start(self) -> None:
        self._attempts = 0
        self._start = self._clock()

    def elapsed(self) -> float:
        if self._start is None:
            return 0.0
        return self._clock() - self._start

    def consume(self) -> bool:
        """Try to consume one attempt. Returns True if allowed."""
        if self._start is None:
            self.start()
        if not retry_allowed(self._attempts, self.max_attempts, self.elapsed(), self.max_seconds):
            return False
        self._attempts += 1
        return True

    @property
    def attempts_used(self) -> int:
        return self._attempts