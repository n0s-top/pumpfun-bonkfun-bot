"""Standard technical indicators over plain price/volume series.

Pure functions: each takes values in time order (oldest first) and returns
``None`` (or an empty list) when the series is too short, rather than a
fabricated number. The caller owns what to do about a short series.
"""

from __future__ import annotations

import math
from itertools import pairwise

_NEUTRAL_RSI = 50.0
_MAX_RSI = 100.0


def sma(values: list[float], period: int) -> list[float]:
    """Simple moving average; element ``j`` averages ``values[j..j+period]``."""
    if period <= 0 or len(values) < period:
        return []
    return [sum(window) / period for window in _windows(values, period)]


def ema(values: list[float], period: int) -> list[float]:
    """Exponential moving average, seeded with the mean of the first ``period``."""
    if period <= 0 or len(values) < period:
        return []
    k = 2.0 / (period + 1)
    average = sum(values[:period]) / period
    series = [average]
    for value in values[period:]:
        average += k * (value - average)
        series.append(average)
    return series


def wilder_smooth(values: list[float], period: int) -> float | None:
    """Wilder's smoothing: seed a mean, then fold each later value in."""
    if period <= 0 or len(values) < period:
        return None
    smoothed = sum(values[:period]) / period
    for value in values[period:]:
        smoothed = (smoothed * (period - 1) + value) / period
    return smoothed


def rsi(closes: list[float], period: int) -> float | None:
    """Wilder's relative strength index of ``closes`` (0..100).

    ``None`` with fewer than ``period + 1`` closes. Flat series is neutral (50);
    gains with no losses is 100.
    """
    if period <= 0 or len(closes) < period + 1:
        return None
    gains = [max(cur - prev, 0.0) for prev, cur in pairwise(closes)]
    losses = [max(prev - cur, 0.0) for prev, cur in pairwise(closes)]
    avg_gain = wilder_smooth(gains, period)
    avg_loss = wilder_smooth(losses, period)
    if avg_gain is None or avg_loss is None:
        return None
    if avg_loss == 0:
        return _MAX_RSI if avg_gain > 0 else _NEUTRAL_RSI
    rs = avg_gain / avg_loss
    return _MAX_RSI - _MAX_RSI / (1.0 + rs)


def vwap(
    highs: list[float], lows: list[float], closes: list[float], volumes: list[float]
) -> float | None:
    """Volume-weighted average of the typical price ``(high+low+close)/3``."""
    if not closes or not (len(highs) == len(lows) == len(closes) == len(volumes)):
        return None
    total_pv = 0.0
    total_volume = 0.0
    for high, low, close, volume in zip(highs, lows, closes, volumes, strict=True):
        total_pv += (high + low + close) / 3.0 * volume
        total_volume += volume
    if total_volume <= 0:
        return None
    return total_pv / total_volume


def bollinger(
    closes: list[float], period: int, num_std: float = 2.0
) -> tuple[float, float, float] | None:
    """``(lower, middle, upper)`` Bollinger bands over the last ``period`` closes."""
    if period <= 0 or len(closes) < period:
        return None
    window = closes[-period:]
    mean = sum(window) / period
    variance = sum((x - mean) ** 2 for x in window) / period
    std = math.sqrt(variance)
    return (mean - num_std * std, mean, mean + num_std * std)


def volume_spike(volumes: list[float], period: int) -> float | None:
    """Latest volume over the mean of the ``period`` before it."""
    if period <= 0 or len(volumes) < period + 1:
        return None
    prior = volumes[-(period + 1) : -1]
    mean = sum(prior) / period
    if mean <= 0:
        return None
    return volumes[-1] / mean


def price_change_pct(values: list[float], lookback: int) -> float | None:
    """Fractional change from ``lookback`` samples ago to the latest value."""
    if lookback <= 0 or len(values) <= lookback:
        return None
    past = values[-lookback - 1]
    if past <= 0:
        return None
    return (values[-1] - past) / past


def drawdown_from_peak(peak: float, current: float) -> float | None:
    """Fractional fall from ``peak`` to ``current``; ``None`` for a non-positive peak."""
    if peak <= 0:
        return None
    return (peak - current) / peak


def _windows(values: list[float], period: int) -> list[list[float]]:
    return [values[i : i + period] for i in range(len(values) - period + 1)]
