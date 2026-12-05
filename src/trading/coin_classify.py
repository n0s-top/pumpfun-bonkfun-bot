"""Speed-based coin fingerprint.

Classifies a coin by how fast it reached a net-flow threshold (the caller
supplies the seconds; 20 SOL of net buys is the usual trigger). The faster the
arrival, the stronger the launch, and the class carries a suggested
trailing-stop fraction (0.08 = 8%) and max-hold window in seconds that a caller
may feed to the exit settings. Nothing here reads the chain or moves funds.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class CoinType(StrEnum):
    """Launch speed band. ``UNKNOWN`` when the flow time is not known yet."""

    ROCKET = "ROCKET"
    BUILDER = "BUILDER"
    GRINDER = "GRINDER"
    SLOW_BURNER = "SLOW_BURNER"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class CoinProfile:
    """A coin's speed band with suggested exit hints.

    ``trailing_stop_pct`` is a fraction of the peak (0.08 = 8%); ``max_hold_seconds``
    is a safety net. Both are ``None`` for ``UNKNOWN`` — the caller keeps its own.
    """

    coin_type: CoinType
    time_to_flow: float | None
    trailing_stop_pct: float | None
    max_hold_seconds: float | None


@dataclass(frozen=True)
class ClassifyLimits:
    """Band edges in seconds and the exit hint each band suggests.

    Bands are half-open: a coin is ``ROCKET`` below ``rocket_seconds``, else
    ``BUILDER`` below ``builder_seconds``, and so on; ``SLOW_BURNER`` is the rest.
    """

    rocket_seconds: float = 15.0
    builder_seconds: float = 30.0
    grinder_seconds: float = 60.0
    rocket_trail: float = 0.08
    builder_trail: float = 0.08
    grinder_trail: float = 0.07
    slow_trail: float = 0.07
    rocket_hold: float = 300.0
    builder_hold: float = 240.0
    grinder_hold: float = 180.0
    slow_hold: float = 180.0


def classify(
    time_to_flow: float | None, limits: ClassifyLimits | None = None
) -> CoinProfile:
    """Classify a coin by the seconds it took to reach the flow threshold.

    ``None`` yields ``UNKNOWN`` with no hints, so a coin that has not reached the
    threshold yet is never forced into a band.
    """
    lim = limits or ClassifyLimits()
    if time_to_flow is None:
        return CoinProfile(CoinType.UNKNOWN, None, None, None)
    bands = (
        (lim.rocket_seconds, CoinType.ROCKET, lim.rocket_trail, lim.rocket_hold),
        (lim.builder_seconds, CoinType.BUILDER, lim.builder_trail, lim.builder_hold),
        (lim.grinder_seconds, CoinType.GRINDER, lim.grinder_trail, lim.grinder_hold),
    )
    for upper, coin_type, trail, hold in bands:
        if time_to_flow < upper:
            return CoinProfile(coin_type, time_to_flow, trail, hold)
    return CoinProfile(
        CoinType.SLOW_BURNER, time_to_flow, lim.slow_trail, lim.slow_hold
    )
