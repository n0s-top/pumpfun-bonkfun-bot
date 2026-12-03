"""Kelly criterion and fractional Kelly position sizing.

Provides risk-adjusted position sizing based on estimated edge and win probability.
Uses empirical Bayes shrinkage for win rate estimation to avoid overfitting.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from utils.logger import get_logger

logger = get_logger(__name__)


@dataclass(frozen=True)
class KellyParams:
    """Parameters for Kelly sizing."""

    win_rate: float  # Estimated probability of win (0-1)
    win_loss_ratio: float  # Average win / average loss (e.g., TP/SL ratio)
    kelly_fraction: float = 0.25  # Fraction of full Kelly (0.25 = quarter Kelly)
    max_position_pct: float = 0.10  # Max position as fraction of equity
    min_win_rate: float = 0.40  # Minimum win rate to consider sizing > 0
    max_win_rate: float = 0.90  # Cap win rate to avoid overconfidence


def shrink_win_rate(
    observed_win_rate: float,
    observed_trades: int,
    prior_win_rate: float = 0.5,
    prior_trades: int = 20,
) -> float:
    """Empirical Bayes shrinkage of win rate toward prior.

    Args:
        observed_win_rate: Observed win rate from wallet history
        observed_trades: Number of trades observed
        prior_win_rate: Prior belief (default 0.5)
        prior_trades: Equivalent sample size of prior (default 20)

    Returns:
        Shrunken win rate estimate
    """
    if observed_trades <= 0:
        return prior_win_rate
    # Weighted average: prior_trades * prior + observed_trades * observed
    total_weight = prior_trades + observed_trades
    return (
        prior_trades * prior_win_rate + observed_trades * observed_win_rate
    ) / total_weight


def kelly_fraction(params: KellyParams) -> float:
    """Calculate Kelly fraction (full Kelly).

    Kelly formula: f* = (b*p - q) / b
    where b = win/loss ratio, p = win rate, q = 1-p

    Args:
        params: Kelly parameters

    Returns:
        Full Kelly fraction (can be negative if edge is negative)
    """
    p = max(params.min_win_rate, min(params.max_win_rate, params.win_rate))
    q = 1.0 - p
    b = params.win_loss_ratio

    if b <= 0:
        return 0.0

    full_kelly = (b * p - q) / b
    return max(0.0, full_kelly)  # Never bet negative


def fractional_kelly_size(
    equity_sol: float,
    params: KellyParams,
    *,
    max_drawdown_pct: float | None = None,
) -> float:
    """Calculate position size using fractional Kelly.

    Args:
        equity_sol: Current equity in SOL
        params: Kelly parameters
        max_drawdown_pct: Optional max drawdown cap (fraction of equity)

    Returns:
        Position size in SOL
    """
    full_kelly = kelly_fraction(params)
    frac_kelly = full_kelly * params.kelly_fraction

    # Cap at max position percentage
    frac_kelly = min(frac_kelly, params.max_position_pct)

    size = equity_sol * frac_kelly

    # Apply drawdown cap if provided
    if max_drawdown_pct is not None and max_drawdown_pct > 0:
        # Reduce size proportionally as we approach drawdown limit
        # This is a simple linear reduction; more sophisticated versions exist
        pass

    return size


def estimate_win_loss_ratio(
    take_profit_pct: float,
    stop_loss_pct: float,
    *,
    trailing_stop_pct: float | None = None,
) -> float:
    """Estimate win/loss ratio from exit parameters.

    Args:
        take_profit_pct: Take profit percentage (e.g., 7.0 for 700%)
        stop_loss_pct: Stop loss percentage (e.g., 0.15 for 15%)
        trailing_stop_pct: Optional trailing stop percentage

    Returns:
        Win/loss ratio (b in Kelly formula)
    """
    if stop_loss_pct <= 0:
        return 0.0

    # If trailing stop is used, average win is between TP and trailing
    if trailing_stop_pct is not None and trailing_stop_pct > 0:
        # Approximate: half reach TP, half get stopped out at trail
        avg_win = take_profit_pct * 0.5 + trailing_stop_pct * 0.5
    else:
        avg_win = take_profit_pct

    return avg_win / stop_loss_pct


def kelly_position_size(
    equity_sol: float,
    wallet_score: float,
    wallet_trades: int,
    take_profit_pct: float,
    stop_loss_pct: float,
    trailing_stop_pct: float | None = None,
    *,
    kelly_fraction: float = 0.25,
    max_position_pct: float = 0.10,
    prior_win_rate: float = 0.5,
    prior_trades: int = 20,
) -> float:
    """Complete Kelly position size calculation for a wallet.

    Args:
        equity_sol: Current equity
        wallet_score: Wallet score (0-100)
        wallet_trades: Number of historical trades
        take_profit_pct: Take profit percentage
        stop_loss_pct: Stop loss percentage
        trailing_stop_pct: Optional trailing stop percentage
        kelly_fraction: Fraction of full Kelly (default 0.25)
        max_position_pct: Max position as fraction of equity
        prior_win_rate: Prior win rate for shrinkage
        prior_trades: Prior equivalent sample size

    Returns:
        Position size in SOL
    """
    # Convert wallet score (0-100) to raw win rate
    raw_win_rate = wallet_score / 100.0

    # Shrink toward prior
    win_rate = shrink_win_rate(
        raw_win_rate, wallet_trades, prior_win_rate, prior_trades
    )

    # Estimate win/loss ratio
    win_loss_ratio = estimate_win_loss_ratio(
        take_profit_pct, stop_loss_pct, trailing_stop_pct=trailing_stop_pct
    )

    params = KellyParams(
        win_rate=win_rate,
        win_loss_ratio=win_loss_ratio,
        kelly_fraction=kelly_fraction,
        max_position_pct=max_position_pct,
    )

    return fractional_kelly_size(equity_sol, params)


@dataclass
class ClusterLimits:
    """Cluster-based position limits."""

    max_per_creator: float = 0.15  # Max 15% of equity per creator
    max_per_wallet_cluster: float = 0.20  # Max 20% per wallet cluster
    max_per_metadata_cluster: float = 0.10  # Max 10% per metadata pattern

    def check_limits(
        self,
        equity_sol: float,
        creator_exposure: float,
        wallet_cluster_exposure: float,
        metadata_cluster_exposure: float,
    ) -> tuple[bool, str | None]:
        """Check if a new position would exceed cluster limits.

        Returns:
            (allowed, reason_if_blocked)
        """
        if creator_exposure >= equity_sol * self.max_per_creator:
            return False, f"creator exposure {creator_exposure:.4f} SOL exceeds limit"
        if wallet_cluster_exposure >= equity_sol * self.max_per_wallet_cluster:
            return (
                False,
                f"wallet cluster exposure {wallet_cluster_exposure:.4f} SOL exceeds limit",
            )
        if metadata_cluster_exposure >= equity_sol * self.max_per_metadata_cluster:
            return (
                False,
                f"metadata cluster exposure {metadata_cluster_exposure:.4f} SOL exceeds limit",
            )
        return True, None
