"""Buyer-pattern rug signals derived from a coin's recent buys.

Pure functions over ``(timestamp, sol_amount, wallet)`` tuples: no network and
no chain reads, so any caller that already holds the buys can score them. The
numbers describe *who* buys and *how*, not price — a rug tends to show up as a
crowd of fresh wallets, near-identical buy sizes, or metronome timing before
the curve is dumped.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from itertools import pairwise

#: One buy: ``(timestamp_seconds, sol_amount, wallet_address)``.
Buy = tuple[float, float, str]

_MIN_CV_SAMPLES = 3
_MIN_UNIFORM_SAMPLES = 5
_UNIFORM_CLUSTER_PCT = 0.10


@dataclass(frozen=True)
class BuyerPatternSignals:
    """Rug signals for one coin. All shares are 0.0..1.0.

    ``buy_count`` is how many buys produced these numbers; below
    ``min_buys`` the pattern shares are not meaningful and ``rug_reason``
    returns ``None``.
    """

    buy_count: int
    buyer_history_pct: float
    fresh_wallet_pct: float
    rug_wallet_pct: float
    buy_size_cv: float
    timing_regularity: float
    uniform_buy_pct: float


@dataclass(frozen=True)
class BuyerPatternLimits:
    """Thresholds above which the pattern is treated as rug-like.

    ``timing_regularity`` and ``uniform_buy_pct`` are "higher is worse";
    ``buy_size_cv`` is "lower is worse". ``min_buys`` gates all of them.
    """

    min_buys: int = 5
    max_fresh_wallet_pct: float = 0.80
    max_rug_wallet_pct: float = 0.20
    max_timing_regularity: float = 0.90
    min_buy_size_cv: float = 0.05
    max_uniform_buy_pct: float = 0.80


def _empty(buy_count: int) -> BuyerPatternSignals:
    return BuyerPatternSignals(
        buy_count=buy_count,
        buyer_history_pct=0.0,
        fresh_wallet_pct=1.0,
        rug_wallet_pct=0.0,
        buy_size_cv=0.0,
        timing_regularity=0.5,
        uniform_buy_pct=0.0,
    )


def analyze_buyer_patterns(
    buy_txs: list[Buy],
    *,
    known_wallets: set[str] | None = None,
    rug_wallets: set[str] | None = None,
) -> BuyerPatternSignals:
    """Score a coin's buys for rug signals.

    A share is computed over the distinct buyer set, except ``buy_size_cv`` and
    ``timing_regularity`` which need at least three buys and fall back to 0.0 /
    0.5 below that. ``known_wallets`` and ``rug_wallets`` are the caller's
    history; empty sets make the history shares 0.0 (unknown, not "clean").
    """
    if not buy_txs:
        return _empty(0)

    known = known_wallets or set()
    rugs = rug_wallets or set()

    wallets = {w for _, _, w in buy_txs}
    buy_amounts = [sol for _, sol, _ in buy_txs if sol > 0]
    buy_times = sorted(ts for ts, _, _ in buy_txs)

    buyer_history_pct = (
        sum(1 for w in wallets if w in known) / len(wallets) if wallets else 0.0
    )
    fresh_wallet_pct = 1.0 - buyer_history_pct
    rug_wallet_pct = (
        sum(1 for w in wallets if w in rugs) / len(wallets) if wallets else 0.0
    )

    buy_size_cv = _coefficient_of_variation(buy_amounts)
    timing_regularity = _timing_regularity(buy_times)
    uniform_buy_pct = _uniform_buy_pct(buy_amounts)

    return BuyerPatternSignals(
        buy_count=len(buy_txs),
        buyer_history_pct=round(buyer_history_pct, 3),
        fresh_wallet_pct=round(fresh_wallet_pct, 3),
        rug_wallet_pct=round(rug_wallet_pct, 3),
        buy_size_cv=round(buy_size_cv, 3),
        timing_regularity=round(timing_regularity, 3),
        uniform_buy_pct=round(uniform_buy_pct, 3),
    )


def rug_reason(
    signals: BuyerPatternSignals, limits: BuyerPatternLimits | None = None
) -> str | None:
    """Return why the buys look rug-like, or ``None`` to pass.

    Returns ``None`` when there are too few buys to judge, so a thin market is
    never rejected on pattern alone.
    """
    lim = limits or BuyerPatternLimits()
    if signals.buy_count < lim.min_buys:
        return None
    checks = (
        (
            signals.fresh_wallet_pct > lim.max_fresh_wallet_pct,
            f"fresh wallets {signals.fresh_wallet_pct} above {lim.max_fresh_wallet_pct}",
        ),
        (
            signals.rug_wallet_pct > lim.max_rug_wallet_pct,
            f"rug wallets {signals.rug_wallet_pct} above {lim.max_rug_wallet_pct}",
        ),
        (
            signals.timing_regularity > lim.max_timing_regularity,
            f"buy timing {signals.timing_regularity} above {lim.max_timing_regularity}",
        ),
        (
            0 < signals.buy_size_cv < lim.min_buy_size_cv,
            f"buy size cv {signals.buy_size_cv} below {lim.min_buy_size_cv}",
        ),
        (
            signals.uniform_buy_pct > lim.max_uniform_buy_pct,
            f"uniform buys {signals.uniform_buy_pct} above {lim.max_uniform_buy_pct}",
        ),
    )
    for failed, reason in checks:
        if failed:
            return reason
    return None


def _coefficient_of_variation(values: list[float]) -> float:
    """Standard deviation over the mean; 0.0 below three values or zero mean."""
    if len(values) < _MIN_CV_SAMPLES:
        return 0.0
    mean = sum(values) / len(values)
    if mean <= 0:
        return 0.0
    variance = sum((x - mean) ** 2 for x in values) / len(values)
    return math.sqrt(variance) / mean


def _timing_regularity(times: list[float]) -> float:
    """0.0..1.0, higher = more evenly spaced (bot-like); 0.5 with <3 buys."""
    if len(times) < _MIN_CV_SAMPLES:
        return 0.5
    gaps = [b - a for a, b in pairwise(times) if b - a > 0]
    if not gaps:
        return 1.0
    mean_gap = sum(gaps) / len(gaps)
    if mean_gap <= 0:
        return 1.0
    variance = sum((g - mean_gap) ** 2 for g in gaps) / len(gaps)
    gap_cv = math.sqrt(variance) / mean_gap
    return 1.0 / (1.0 + gap_cv)


def _uniform_buy_pct(values: list[float]) -> float:
    """Share of buys within 10% of the modal (0.01-rounded) size; 0.0 <5 buys."""
    if len(values) < _MIN_UNIFORM_SAMPLES:
        return 0.0
    most_common_size, _ = Counter(round(a, 2) for a in values).most_common(1)[0]
    if most_common_size <= 0:
        return 0.0
    cluster = sum(
        1
        for a in values
        if abs(a - most_common_size) / most_common_size < _UNIFORM_CLUSTER_PCT
    )
    return cluster / len(values)
