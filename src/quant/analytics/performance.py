from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

import numpy as np

from quant.core.data import Position, Venue
from quant.portfolio.manager import PortfolioSummary


@dataclass
class AttributionResult:
    total_return: Decimal
    asset_allocation: dict[str, Decimal]
    selection_effect: dict[str, Decimal]
    timing_effect: dict[str, Decimal]
    interaction_effect: dict[str, Decimal]
    venue_allocation: dict[Venue, Decimal]
    strategy_allocation: dict[str, Decimal]
    factor_exposures: dict[str, Decimal]
    factor_returns: dict[str, Decimal]


@dataclass
class PerformanceMetrics:
    total_return: Decimal
    annualized_return: Decimal
    volatility: Decimal
    sharpe_ratio: Decimal
    sortino_ratio: Decimal
    calmar_ratio: Decimal
    max_drawdown: Decimal
    max_drawdown_pct: Decimal
    var_95: Decimal
    var_99: Decimal
    cvar_95: Decimal
    cvar_99: Decimal
    skewness: Decimal
    kurtosis: Decimal
    win_rate: Decimal
    profit_factor: Decimal
    avg_win: Decimal
    avg_loss: Decimal
    avg_holding_period: Decimal
    best_trade: Decimal
    worst_trade: Decimal
    consecutive_wins: int
    consecutive_losses: int
    recovery_factor: Decimal
    ulcer_index: Decimal


class PerformanceAnalytics:
    def __init__(self):
        self._returns: list[Decimal] = []
        self._equity_curve: list[tuple[float, Decimal]] = []
        self._trades: list[dict] = []

    def update(self, equity: Decimal, timestamp: float) -> None:
        self._equity_curve.append((timestamp, equity))
        if len(self._equity_curve) > 1:
            prev_equity = self._equity_curve[-2][1]
            if prev_equity > 0:
                ret = (equity - prev_equity) / prev_equity
                self._returns.append(ret)

    def add_trade(self, trade: dict) -> None:
        self._trades.append(trade)

    def calculate_metrics(self) -> PerformanceMetrics:
        if not self._returns:
            return self._empty_metrics()

        returns = np.array([float(r) for r in self._returns])
        equity = np.array([float(e[1]) for e in self._equity_curve])

        total_return = (equity[-1] / equity[0] - 1) if equity[0] > 0 else 0
        annualized = (
            (1 + total_return) ** (252 / len(returns)) - 1 if len(returns) > 0 else 0
        )
        volatility = np.std(returns) * np.sqrt(252)
        sharpe = (
            np.mean(returns) / np.std(returns) * np.sqrt(252)
            if np.std(returns) > 0
            else 0
        )

        negative_returns = returns[returns < 0]
        sortino = (
            np.mean(returns) / np.std(negative_returns) * np.sqrt(252)
            if len(negative_returns) > 0 and np.std(negative_returns) > 0
            else 0
        )

        peak = np.maximum.accumulate(equity)
        drawdown = (peak - equity) / peak
        max_dd = np.max(drawdown) if len(drawdown) > 0 else 0
        calmar = annualized / max_dd if max_dd > 0 else 0

        var_95 = -np.percentile(returns, 5) if len(returns) > 0 else 0
        var_99 = -np.percentile(returns, 1) if len(returns) > 0 else 0
        cvar_95 = (
            -np.mean(returns[returns <= -var_95])
            if len(returns[returns <= -var_95]) > 0
            else 0
        )
        cvar_99 = (
            -np.mean(returns[returns <= -var_99])
            if len(returns[returns <= -var_99]) > 0
            else 0
        )

        skewness = self._skewness(returns)
        kurtosis = self._kurtosis(returns)

        winning = [t for t in self._trades if t.get("pnl", 0) > 0]
        losing = [t for t in self._trades if t.get("pnl", 0) < 0]
        win_rate = len(winning) / len(self._trades) if self._trades else 0
        profit_factor = (
            sum(t.get("pnl", 0) for t in winning)
            / abs(sum(t.get("pnl", 0) for t in losing))
            if losing
            else float("inf")
        )
        avg_win = np.mean([t.get("pnl", 0) for t in winning]) if winning else 0
        avg_loss = np.mean([t.get("pnl", 0) for t in losing]) if losing else 0
        best_trade = max([t.get("pnl", 0) for t in self._trades]) if self._trades else 0
        worst_trade = (
            min([t.get("pnl", 0) for t in self._trades]) if self._trades else 0
        )

        consecutive_wins = self._max_consecutive(
            self._trades, lambda t: t.get("pnl", 0) > 0
        )
        consecutive_losses = self._max_consecutive(
            self._trades, lambda t: t.get("pnl", 0) < 0
        )

        recovery_factor = total_return / max_dd if max_dd > 0 else 0
        ulcer_index = self._ulcer_index(equity)

        return PerformanceMetrics(
            total_return=Decimal(str(total_return)),
            annualized_return=Decimal(str(annualized)),
            volatility=Decimal(str(volatility)),
            sharpe_ratio=Decimal(str(sharpe)),
            sortino_ratio=Decimal(str(sortino)),
            calmar_ratio=Decimal(str(calmar)),
            max_drawdown=Decimal(str(max_dd * equity[0])),
            max_drawdown_pct=Decimal(str(max_dd * 100)),
            var_95=Decimal(str(var_95)),
            var_99=Decimal(str(var_99)),
            cvar_95=Decimal(str(cvar_95)),
            cvar_99=Decimal(str(cvar_99)),
            skewness=Decimal(str(skewness)),
            kurtosis=Decimal(str(kurtosis)),
            win_rate=Decimal(str(win_rate)),
            profit_factor=Decimal(str(profit_factor)),
            avg_win=Decimal(str(avg_win)),
            avg_loss=Decimal(str(avg_loss)),
            avg_holding_period=Decimal("0"),
            best_trade=Decimal(str(best_trade)),
            worst_trade=Decimal(str(worst_trade)),
            consecutive_wins=consecutive_wins,
            consecutive_losses=consecutive_losses,
            recovery_factor=Decimal(str(recovery_factor)),
            ulcer_index=Decimal(str(ulcer_index)),
        )

    def _empty_metrics(self) -> PerformanceMetrics:
        return PerformanceMetrics(
            total_return=Decimal("0"),
            annualized_return=Decimal("0"),
            volatility=Decimal("0"),
            sharpe_ratio=Decimal("0"),
            sortino_ratio=Decimal("0"),
            calmar_ratio=Decimal("0"),
            max_drawdown=Decimal("0"),
            max_drawdown_pct=Decimal("0"),
            var_95=Decimal("0"),
            var_99=Decimal("0"),
            cvar_95=Decimal("0"),
            cvar_99=Decimal("0"),
            skewness=Decimal("0"),
            kurtosis=Decimal("0"),
            win_rate=Decimal("0"),
            profit_factor=Decimal("0"),
            avg_win=Decimal("0"),
            avg_loss=Decimal("0"),
            avg_holding_period=Decimal("0"),
            best_trade=Decimal("0"),
            worst_trade=Decimal("0"),
            consecutive_wins=0,
            consecutive_losses=0,
            recovery_factor=Decimal("0"),
            ulcer_index=Decimal("0"),
        )

    def _skewness(self, returns: np.ndarray) -> float:
        if len(returns) < 3:
            return 0
        mean = np.mean(returns)
        std = np.std(returns)
        if std == 0:
            return 0
        return np.mean(((returns - mean) / std) ** 3)

    def _kurtosis(self, returns: np.ndarray) -> float:
        if len(returns) < 4:
            return 0
        mean = np.mean(returns)
        std = np.std(returns)
        if std == 0:
            return 0
        return np.mean(((returns - mean) / std) ** 4) - 3

    def _max_consecutive(self, trades: list[dict], predicate) -> int:
        max_consec = 0
        current = 0
        for t in trades:
            if predicate(t):
                current += 1
                max_consec = max(max_consec, current)
            else:
                current = 0
        return max_consec

    def _ulcer_index(self, equity: np.ndarray) -> float:
        if len(equity) < 2:
            return 0
        peak = np.maximum.accumulate(equity)
        drawdown = (peak - equity) / peak
        return np.sqrt(np.mean(drawdown**2)) * 100


class AttributionAnalyzer:
    def __init__(self):
        self._position_history: list[dict] = []
        self._benchmark_returns: dict[str, list[float]] = {}

    def record_position(self, position: Position, timestamp: float) -> None:
        self._position_history.append(
            {
                "symbol": position.symbol,
                "venue": position.venue,
                "side": position.side,
                "size": float(position.size),
                "entry_price": float(position.entry_price),
                "mark_price": float(position.mark_price),
                "unrealized_pnl": float(position.unrealized_pnl),
                "realized_pnl": float(position.realized_pnl),
                "timestamp": timestamp,
            }
        )

    def set_benchmark(self, symbol: str, returns: list[float]) -> None:
        self._benchmark_returns[symbol] = returns

    def analyze(self, portfolio_summary: PortfolioSummary) -> AttributionResult:
        asset_returns = defaultdict(list)
        venue_returns = defaultdict(list)

        for pos in portfolio_summary.positions:
            if pos.notional > 0:
                ret = float(pos.total_pnl / pos.notional) if pos.notional > 0 else 0
                asset_returns[pos.symbol].append(ret)
                venue_returns[pos.venue].append(ret)

        asset_allocation = {
            k: Decimal(str(np.mean(v))) for k, v in asset_returns.items() if v
        }
        venue_allocation = {
            k: Decimal(str(np.mean(v))) for k, v in venue_returns.items() if v
        }

        return AttributionResult(
            total_return=portfolio_summary.total_pnl,
            asset_allocation=asset_allocation,
            selection_effect={},
            timing_effect={},
            interaction_effect={},
            venue_allocation=venue_allocation,
            strategy_allocation={},
            factor_exposures={},
            factor_returns={},
        )


class ReportGenerator:
    def __init__(
        self, analytics: PerformanceAnalytics, attribution: AttributionAnalyzer
    ):
        self.analytics = analytics
        self.attribution = attribution

    def generate_report(self, portfolio_summary: PortfolioSummary) -> str:
        metrics = self.analytics.calculate_metrics()
        attribution = self.attribution.analyze(portfolio_summary)

        lines = [
            "=" * 60,
            "QUANT TRADING PERFORMANCE REPORT",
            "=" * 60,
            "",
            "PORTFOLIO SUMMARY",
            "-" * 30,
            f"Total Value:        ${portfolio_summary.total_value:,.2f}",
            f"Total Cash:         ${portfolio_summary.total_cash:,.2f}",
            f"Positions Value:    ${portfolio_summary.total_positions_value:,.2f}",
            f"Total PnL:          ${portfolio_summary.total_pnl:,.2f}",
            f"Daily PnL:          ${portfolio_summary.daily_pnl:,.2f}",
            "",
            "RETURN METRICS",
            "-" * 30,
            f"Total Return:       {metrics.total_return_pct:.2f}%",
            f"Annualized Return:  {metrics.annualized_return:.2f}%",
            f"Volatility:         {metrics.volatility:.2f}%",
            "",
            "RISK METRICS",
            "-" * 30,
            f"Sharpe Ratio:       {metrics.sharpe_ratio:.2f}",
            f"Sortino Ratio:      {metrics.sortino_ratio:.2f}",
            f"Calmar Ratio:       {metrics.calmar_ratio:.2f}",
            f"Max Drawdown:       {metrics.max_drawdown_pct:.2f}%",
            f"VaR 95%:            {metrics.var_95:.2f}%",
            f"VaR 99%:            {metrics.var_99:.2f}%",
            f"CVaR 95%:           {metrics.cvar_95:.2f}%",
            f"CVaR 99%:           {metrics.cvar_99:.2f}%",
            "",
            "TRADE STATISTICS",
            "-" * 30,
            f"Win Rate:           {metrics.win_rate:.2%}",
            f"Profit Factor:      {metrics.profit_factor:.2f}",
            f"Avg Win:            ${metrics.avg_win:.2f}",
            f"Avg Loss:           ${metrics.avg_loss:.2f}",
            f"Best Trade:         ${metrics.best_trade:.2f}",
            f"Worst Trade:        ${metrics.worst_trade:.2f}",
            f"Consecutive Wins:   {metrics.consecutive_wins}",
            f"Consecutive Losses: {metrics.consecutive_losses}",
            "",
            "ATTRIBUTION",
            "-" * 30,
        ]

        for symbol, ret in attribution.asset_allocation.items():
            lines.append(f"  {symbol}: {ret:.2f}%")

        lines.extend(["", "VENUE ALLOCATION", "-" * 30])
        for venue, ret in attribution.venue_allocation.items():
            lines.append(f"  {venue.value}: {ret:.2f}%")

        lines.extend(["", "POSITIONS", "-" * 30])
        for pos in portfolio_summary.positions:
            lines.append(
                f"  {pos.symbol} ({pos.venue.value}): {pos.side.value} {pos.size} @ ${pos.entry_price:.4f} -> ${pos.mark_price:.4f} | PnL: ${pos.total_pnl:.2f} ({pos.pnl_pct:.2f}%)"
            )

        lines.append("")
        lines.append("=" * 60)

        return "\n".join(lines)

    def generate_json(self, portfolio_summary: PortfolioSummary) -> dict:
        metrics = self.analytics.calculate_metrics()
        attribution = self.attribution.analyze(portfolio_summary)

        return {
            "portfolio": {
                "total_value": float(portfolio_summary.total_value),
                "total_cash": float(portfolio_summary.total_cash),
                "positions_value": float(portfolio_summary.total_positions_value),
                "total_pnl": float(portfolio_summary.total_pnl),
                "daily_pnl": float(portfolio_summary.daily_pnl),
            },
            "metrics": {
                "total_return": float(metrics.total_return),
                "annualized_return": float(metrics.annualized_return),
                "volatility": float(metrics.volatility),
                "sharpe_ratio": float(metrics.sharpe_ratio),
                "sortino_ratio": float(metrics.sortino_ratio),
                "calmar_ratio": float(metrics.calmar_ratio),
                "max_drawdown": float(metrics.max_drawdown),
                "max_drawdown_pct": float(metrics.max_drawdown_pct),
                "var_95": float(metrics.var_95),
                "var_99": float(metrics.var_99),
                "cvar_95": float(metrics.cvar_95),
                "cvar_99": float(metrics.cvar_99),
                "win_rate": float(metrics.win_rate),
                "profit_factor": float(metrics.profit_factor),
                "avg_win": float(metrics.avg_win),
                "avg_loss": float(metrics.avg_loss),
                "best_trade": float(metrics.best_trade),
                "worst_trade": float(metrics.worst_trade),
            },
            "attribution": {
                "by_asset": {
                    k: float(v) for k, v in attribution.asset_allocation.items()
                },
                "by_venue": {
                    k.value: float(v) for k, v in attribution.venue_allocation.items()
                },
            },
            "positions": [
                {
                    "symbol": p.symbol,
                    "venue": p.venue.value,
                    "side": p.side.value,
                    "size": float(p.size),
                    "entry_price": float(p.entry_price),
                    "mark_price": float(p.mark_price),
                    "unrealized_pnl": float(p.unrealized_pnl),
                    "realized_pnl": float(p.realized_pnl),
                    "total_pnl": float(p.total_pnl),
                    "pnl_pct": float(p.pnl_pct),
                }
                for p in portfolio_summary.positions
            ],
        }
