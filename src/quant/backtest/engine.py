from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import numpy as np
import pandas as pd

from quant.config.settings import BacktestConfig
from quant.core.data import (
    Fill,
    Order,
    OrderStatus,
    Venue,
)
from quant.portfolio.manager import PortfolioManager
from quant.risk.manager import RiskManager
from quant.strategy.base import BaseStrategy, StrategyManager


@dataclass
class BacktestResult:
    config: BacktestConfig
    initial_capital: Decimal
    final_value: Decimal
    total_return: Decimal
    total_return_pct: Decimal
    annualized_return: Decimal
    sharpe_ratio: Decimal
    sortino_ratio: Decimal
    max_drawdown: Decimal
    max_drawdown_pct: Decimal
    win_rate: Decimal
    profit_factor: Decimal
    total_trades: int
    winning_trades: int
    losing_trades: int
    avg_win: Decimal
    avg_loss: Decimal
    avg_holding_period: Decimal
    daily_returns: list[Decimal]
    equity_curve: list[tuple[float, Decimal]]
    trades: list[dict]
    positions: list[dict]
    metrics: dict[str, Any]


class BacktestEngine:
    def __init__(self, config: BacktestConfig):
        self.config = config
        self._data: dict[str, dict[Venue, pd.DataFrame]] = {}
        self._current_time: float = 0
        self._portfolio_manager: PortfolioManager | None = None
        self._risk_manager: RiskManager | None = None
        self._strategy_manager: StrategyManager | None = None
        self._fills: list[Fill] = []
        self._orders: dict[str, Order] = {}
        self._equity_curve: list[tuple[float, Decimal]] = []
        self._daily_returns: list[Decimal] = []
        self._trade_log: list[dict] = []

    def load_data(self, data: dict[str, dict[Venue, pd.DataFrame]]) -> None:
        self._data = data

    async def run(self, strategies: list[BaseStrategy]) -> BacktestResult:
        self._initialize_backtest()

        all_timestamps = self._get_all_timestamps()
        start_idx = self.config.warmup_bars

        for i in range(start_idx, len(all_timestamps)):
            self._current_time = all_timestamps[i]
            await self._process_bar(all_timestamps[i])

            if i % 1000 == 0:
                self._record_equity()

        self._finalize_backtest()
        return self._generate_result()

    def _initialize_backtest(self) -> None:
        self._fills = []
        self._orders = {}
        self._equity_curve = []
        self._daily_returns = []
        self._trade_log = []

    def _get_all_timestamps(self) -> list[float]:
        timestamps = set()
        for symbol_data in self._data.values():
            for df in symbol_data.values():
                if "timestamp" in df.columns:
                    timestamps.update(df["timestamp"].tolist())
        return sorted(timestamps)

    async def _process_bar(self, timestamp: float) -> None:
        for symbol, venue_data in self._data.items():
            for venue, df in venue_data.items():
                bar = (
                    df[df["timestamp"] <= timestamp].iloc[-1]
                    if len(df[df["timestamp"] <= timestamp]) > 0
                    else None
                )
                if bar is None:
                    continue

                self._update_market_data(symbol, venue, bar, timestamp)

        self._process_pending_orders(timestamp)
        self._update_positions(timestamp)

    def _update_market_data(
        self, symbol: str, venue: Venue, bar: pd.Series, timestamp: float
    ) -> None:
        pass

    def _process_pending_orders(self, timestamp: float) -> None:
        filled_orders = []
        for order_id, order in self._orders.items():
            if order.status == OrderStatus.SUBMITTED:
                filled = self._check_fill(order, timestamp)
                if filled:
                    order.status = OrderStatus.FILLED
                    order.filled_size = order.size
                    order.avg_fill_price = filled["price"]
                    filled_orders.append(order_id)
                    self._create_fill(order, filled, timestamp)

        for order_id in filled_orders:
            self._orders.pop(order_id, None)

    def _check_fill(self, order: Order, timestamp: float) -> dict | None:
        return None

    def _create_fill(self, order: Order, fill_data: dict, timestamp: float) -> None:
        fill = Fill(
            order_id=order.client_order_id,
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            venue=order.venue,
            side=order.side,
            price=fill_data["price"],
            size=fill_data["size"],
            fee=fill_data.get("fee", Decimal("0")),
            timestamp=timestamp,
        )
        self._fills.append(fill)
        self._trade_log.append(
            {
                "timestamp": timestamp,
                "symbol": order.symbol,
                "venue": order.venue.value,
                "side": order.side.value,
                "price": float(fill_data["price"]),
                "size": float(fill_data["size"]),
                "fee": float(fill_data.get("fee", 0)),
                "order_id": order.client_order_id,
            }
        )

    def _update_positions(self, timestamp: float) -> None:
        pass

    def _record_equity(self) -> None:
        pass

    def _finalize_backtest(self) -> None:
        pass

    def _generate_result(self) -> BacktestResult:
        daily_returns = (
            np.array([float(r) for r in self._daily_returns])
            if self._daily_returns
            else np.array([0])
        )

        total_return = (
            self._equity_curve[-1][1] / self.config.initial_capital - 1
            if self._equity_curve
            else Decimal("0")
        )
        annualized = (
            (Decimal("1") + total_return)
            ** (Decimal("252") / Decimal(str(len(self._daily_returns))))
            - Decimal("1")
            if self._daily_returns
            else Decimal("0")
        )

        sharpe = (
            Decimal(str(np.mean(daily_returns) / np.std(daily_returns) * np.sqrt(252)))
            if len(daily_returns) > 1 and np.std(daily_returns) > 0
            else Decimal("0")
        )
        sortino = (
            Decimal(
                str(
                    np.mean(daily_returns)
                    / np.std([r for r in daily_returns if r < 0])
                    * np.sqrt(252)
                )
            )
            if len([r for r in daily_returns if r < 0]) > 0
            else Decimal("0")
        )

        equity_values = (
            [float(e[1]) for e in self._equity_curve]
            if self._equity_curve
            else [float(self.config.initial_capital)]
        )
        peak = np.maximum.accumulate(equity_values)
        drawdown = (peak - equity_values) / peak
        max_dd = Decimal(str(np.max(drawdown))) if len(drawdown) > 0 else Decimal("0")

        winning = [t for t in self._trade_log if t.get("pnl", 0) > 0]
        losing = [t for t in self._trade_log if t.get("pnl", 0) < 0]

        return BacktestResult(
            config=self.config,
            initial_capital=self.config.initial_capital,
            final_value=self._equity_curve[-1][1]
            if self._equity_curve
            else self.config.initial_capital,
            total_return=total_return,
            total_return_pct=total_return * 100,
            annualized_return=annualized,
            sharpe_ratio=sharpe,
            sortino_ratio=sortino,
            max_drawdown=max_dd * self.config.initial_capital,
            max_drawdown_pct=max_dd * 100,
            win_rate=Decimal(str(len(winning) / len(self._trade_log)))
            if self._trade_log
            else Decimal("0"),
            profit_factor=Decimal(
                str(
                    sum(t.get("pnl", 0) for t in winning)
                    / abs(sum(t.get("pnl", 0) for t in losing))
                )
            )
            if losing
            else Decimal("inf"),
            total_trades=len(self._trade_log),
            winning_trades=len(winning),
            losing_trades=len(losing),
            avg_win=Decimal(str(np.mean([t.get("pnl", 0) for t in winning])))
            if winning
            else Decimal("0"),
            avg_loss=Decimal(str(np.mean([t.get("pnl", 0) for t in losing])))
            if losing
            else Decimal("0"),
            avg_holding_period=Decimal("0"),
            daily_returns=self._daily_returns,
            equity_curve=self._equity_curve,
            trades=self._trade_log,
            positions=[],
            metrics={},
        )


class WalkForwardOptimizer:
    def __init__(
        self, config: BacktestConfig, train_window: int = 60, test_window: int = 20
    ):
        self.config = config
        self.train_window = train_window
        self.test_window = test_window

    def optimize(self, strategy_class: type, param_grid: dict, data: dict) -> dict:
        pass


class MonteCarloSimulator:
    def __init__(self, backtest_result: BacktestResult, n_simulations: int = 1000):
        self.result = backtest_result
        self.n_simulations = n_simulations

    def run(self) -> dict:
        returns = [float(r) for r in self.result.daily_returns]
        if not returns:
            return {}

        simulations = []
        for _ in range(self.n_simulations):
            sim_returns = np.random.choice(returns, size=len(returns), replace=True)
            cum_returns = np.cumprod(1 + sim_returns) - 1
            simulations.append(cum_returns[-1])

        return {
            "mean": np.mean(simulations),
            "std": np.std(simulations),
            "var_95": np.percentile(simulations, 5),
            "var_99": np.percentile(simulations, 1),
            "max": np.max(simulations),
            "min": np.min(simulations),
            "percentiles": {
                "10": np.percentile(simulations, 10),
                "25": np.percentile(simulations, 25),
                "50": np.percentile(simulations, 50),
                "75": np.percentile(simulations, 75),
                "90": np.percentile(simulations, 90),
            },
        }
