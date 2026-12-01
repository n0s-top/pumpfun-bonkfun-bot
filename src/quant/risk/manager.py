from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Any

import numpy as np

from quant.core.data import Portfolio, Venue
from quant.core.engine import Component
from quant.core.events import Event, EventType


class RiskLevel(Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class AlertType(Enum):
    POSITION_LIMIT = "position_limit"
    VAR_BREACH = "var_breach"
    DRAWDOWN = "drawdown"
    DAILY_LOSS = "daily_loss"
    LEVERAGE = "leverage"
    CONCENTRATION = "concentration"
    MARGIN_CALL = "margin_call"


@dataclass
class RiskAlert:
    alert_type: AlertType
    level: RiskLevel
    message: str
    symbol: str | None = None
    venue: Venue | None = None
    current_value: Decimal = Decimal("0")
    limit_value: Decimal = Decimal("0")
    timestamp: float = 0.0


@dataclass
class RiskMetrics:
    portfolio_var: Decimal = Decimal("0")
    portfolio_var_pct: Decimal = Decimal("0")
    max_drawdown: Decimal = Decimal("0")
    current_drawdown: Decimal = Decimal("0")
    daily_pnl: Decimal = Decimal("0")
    daily_loss_pct: Decimal = Decimal("0")
    leverage: Decimal = Decimal("0")
    max_position_pct: Decimal = Decimal("0")
    max_venue_exposure_pct: Decimal = Decimal("0")
    max_symbol_exposure_pct: Decimal = Decimal("0")
    timestamp: float = 0.0


class VaRCalculator:
    def __init__(
        self,
        confidence: Decimal = Decimal("0.99"),
        horizon_days: int = 1,
        lookback: int = 252,
    ):
        self.confidence = confidence
        self.horizon_days = horizon_days
        self.lookback = lookback
        self._returns_history: dict[str, deque] = {}

    def update_returns(self, symbol: str, venue: Venue, returns: list[float]) -> None:
        key = f"{venue.value}_{symbol}"
        if key not in self._returns_history:
            self._returns_history[key] = deque(maxlen=self.lookback)
        self._returns_history[key].extend(returns)

    def calculate_var(
        self, portfolio: Portfolio, prices: dict[str, dict[Venue, Decimal]]
    ) -> Decimal:
        if not self._returns_history:
            return Decimal("0")

        positions = []
        weights = []
        returns_matrix = []

        for venue, account in portfolio.accounts.items():
            for symbol, position in account.positions.items():
                key = f"{venue.value}_{symbol}"
                if (
                    key in self._returns_history
                    and len(self._returns_history[key]) >= 30
                ):
                    positions.append((symbol, venue))
                    weight = float(position.notional)
                    weights.append(weight)
                    returns_matrix.append(list(self._returns_history[key]))

        if not positions:
            return Decimal("0")

        total_weight = sum(weights)
        if total_weight == 0:
            return Decimal("0")

        weights = np.array(weights) / total_weight
        returns_matrix = np.array(returns_matrix).T

        portfolio_returns = np.dot(returns_matrix, weights)
        var_value = -np.percentile(
            portfolio_returns, (1 - float(self.confidence)) * 100
        )
        var_value *= np.sqrt(self.horizon_days)

        portfolio_value = sum(
            float(pos.notional)
            for account in portfolio.accounts.values()
            for pos in account.positions.values()
        )

        return (
            Decimal(str(var_value * portfolio_value))
            if portfolio_value > 0
            else Decimal("0")
        )

    def calculate_component_var(
        self, portfolio: Portfolio, prices: dict[str, dict[Venue, Decimal]]
    ) -> dict[str, Decimal]:
        component_vars = {}
        for venue, account in portfolio.accounts.items():
            for symbol, position in account.positions.items():
                key = f"{venue.value}_{symbol}"
                if (
                    key in self._returns_history
                    and len(self._returns_history[key]) >= 30
                ):
                    returns = np.array(list(self._returns_history[key]))
                    var = -np.percentile(returns, (1 - float(self.confidence)) * 100)
                    var *= np.sqrt(self.horizon_days)
                    notional = float(position.notional)
                    component_vars[key] = Decimal(str(var * notional))
        return component_vars


class RiskManager(Component):
    def __init__(self, config: Any, engine: Any, event_bus: Any = None):
        super().__init__("risk_manager", event_bus)
        self.config = config
        self.engine = engine
        self.risk_config = config.risk
        self.var_calculator = VaRCalculator(
            confidence=self.risk_config.var_confidence,
            horizon_days=self.risk_config.var_horizon_days,
        )
        self._alerts: list[RiskAlert] = []
        self._daily_pnl_history: deque = deque(maxlen=252)
        self._peak_value = Decimal("0")
        self._metrics = RiskMetrics()

    async def start(self) -> None:
        self.event_bus.subscribe(EventType.FILL, self._on_fill)
        self.event_bus.subscribe(EventType.PORTFOLIO_UPDATE, self._on_portfolio_update)

    async def stop(self) -> None:
        pass

    def _on_fill(self, event: Event) -> None:
        pass

    def _on_portfolio_update(self, event: Event) -> None:
        portfolio = event.payload
        self._update_metrics(portfolio)
        self._check_risk_limits(portfolio)

    def _update_metrics(self, portfolio: Portfolio) -> None:
        self._metrics.timestamp = __import__("time").time()

        total_value = Decimal("0")
        for account in portfolio.accounts.values():
            for balance in account.balances.values():
                total_value += balance.total
            for position in account.positions.values():
                total_value += position.notional

        self._peak_value = max(self._peak_value, total_value)

        self._metrics.current_drawdown = (
            (self._peak_value - total_value) / self._peak_value * 100
            if self._peak_value > 0
            else Decimal("0")
        )
        self._metrics.max_drawdown = max(
            self._metrics.max_drawdown, self._metrics.current_drawdown
        )

        self._metrics.daily_pnl = portfolio.daily_pnl_usd
        self._metrics.daily_loss_pct = (
            abs(portfolio.daily_pnl_usd) / total_value * 100
            if total_value > 0
            else Decimal("0")
        )

        total_notional = Decimal("0")
        for account in portfolio.accounts.values():
            for position in account.positions.values():
                total_notional += position.notional

        self._metrics.leverage = (
            total_notional / total_value if total_value > 0 else Decimal("0")
        )

        max_pos_pct = Decimal("0")
        venue_exposure: dict[Venue, Decimal] = {}
        symbol_exposure: dict[str, Decimal] = {}

        for venue, account in portfolio.accounts.items():
            venue_notional = Decimal("0")
            for position in account.positions.values():
                pos_pct = (
                    position.notional / total_value * 100
                    if total_value > 0
                    else Decimal("0")
                )
                max_pos_pct = max(max_pos_pct, pos_pct)

                venue_notional += position.notional
                symbol_exposure[position.symbol] = (
                    symbol_exposure.get(position.symbol, Decimal("0"))
                    + position.notional
                )

            venue_exposure[venue] = venue_notional

        self._metrics.max_position_pct = max_pos_pct

        max_venue_pct = Decimal("0")
        for venue, notional in venue_exposure.items():
            pct = notional / total_value * 100 if total_value > 0 else Decimal("0")
            max_venue_pct = max(max_venue_pct, pct)
        self._metrics.max_venue_exposure_pct = max_venue_pct

        max_symbol_pct = Decimal("0")
        for symbol, notional in symbol_exposure.items():
            pct = notional / total_value * 100 if total_value > 0 else Decimal("0")
            max_symbol_pct = max(max_symbol_pct, pct)
        self._metrics.max_symbol_exposure_pct = max_symbol_pct

    def _check_risk_limits(self, portfolio: Portfolio) -> None:
        self._check_var_limit(portfolio)
        self._check_position_limits(portfolio)
        self._check_drawdown_limit(portfolio)
        self._check_daily_loss_limit(portfolio)
        self._check_leverage_limit(portfolio)
        self._check_concentration_limits(portfolio)

    def _check_var_limit(self, portfolio: Portfolio) -> None:
        prices = {}
        for venue, account in portfolio.accounts.items():
            for symbol, position in account.positions.items():
                if symbol not in prices:
                    prices[symbol] = {}
                prices[symbol][venue] = position.mark_price

        var = self.var_calculator.calculate_var(portfolio, prices)
        total_value = sum(
            float(bal.total)
            for account in portfolio.accounts.values()
            for bal in account.balances.values()
        ) + sum(
            float(pos.notional)
            for account in portfolio.accounts.values()
            for pos in account.positions.values()
        )

        if total_value > 0:
            var_pct = Decimal(str(var)) / Decimal(str(total_value)) * 100
            self._metrics.portfolio_var = var
            self._metrics.portfolio_var_pct = var_pct

            if var_pct > self.risk_config.max_portfolio_var_pct:
                self._raise_alert(
                    RiskAlert(
                        alert_type=AlertType.VAR_BREACH,
                        level=RiskLevel.HIGH,
                        message=f"Portfolio VaR {var_pct:.2f}% exceeds limit {self.risk_config.max_portfolio_var_pct}%",
                        current_value=var_pct,
                        limit_value=self.risk_config.max_portfolio_var_pct,
                    )
                )

    def _check_position_limits(self, portfolio: Portfolio) -> None:
        total_value = sum(
            float(bal.total)
            for account in portfolio.accounts.values()
            for bal in account.balances.values()
        ) + sum(
            float(pos.notional)
            for account in portfolio.accounts.values()
            for pos in account.positions.values()
        )

        if total_value == 0:
            return

        for venue, account in portfolio.accounts.items():
            for symbol, position in account.positions.items():
                pos_pct = float(position.notional) / total_value * 100
                if pos_pct > float(self.risk_config.max_position_pct):
                    self._raise_alert(
                        RiskAlert(
                            alert_type=AlertType.POSITION_LIMIT,
                            level=RiskLevel.HIGH,
                            message=f"Position {symbol} on {venue.value} is {pos_pct:.2f}% of portfolio, limit {self.risk_config.max_position_pct}%",
                            symbol=symbol,
                            venue=venue,
                            current_value=Decimal(str(pos_pct)),
                            limit_value=self.risk_config.max_position_pct,
                        )
                    )

    def _check_drawdown_limit(self, portfolio: Portfolio) -> None:
        if self._metrics.current_drawdown > self.risk_config.max_drawdown_pct:
            self._raise_alert(
                RiskAlert(
                    alert_type=AlertType.DRAWDOWN,
                    level=RiskLevel.CRITICAL,
                    message=f"Current drawdown {self._metrics.current_drawdown:.2f}% exceeds limit {self.risk_config.max_drawdown_pct}%",
                    current_value=self._metrics.current_drawdown,
                    limit_value=self.risk_config.max_drawdown_pct,
                )
            )

    def _check_daily_loss_limit(self, portfolio: Portfolio) -> None:
        if portfolio.daily_pnl_usd < -float(self.risk_config.daily_loss_limit_usd):
            self._raise_alert(
                RiskAlert(
                    alert_type=AlertType.DAILY_LOSS,
                    level=RiskLevel.CRITICAL,
                    message=f"Daily loss ${abs(portfolio.daily_pnl_usd):.2f} exceeds limit ${self.risk_config.daily_loss_limit_usd}",
                    current_value=Decimal(str(abs(portfolio.daily_pnl_usd))),
                    limit_value=self.risk_config.daily_loss_limit_usd,
                )
            )

    def _check_leverage_limit(self, portfolio: Portfolio) -> None:
        if self._metrics.leverage > self.risk_config.max_leverage:
            self._raise_alert(
                RiskAlert(
                    alert_type=AlertType.LEVERAGE,
                    level=RiskLevel.HIGH,
                    message=f"Portfolio leverage {self._metrics.leverage:.2f}x exceeds limit {self.risk_config.max_leverage}x",
                    current_value=self._metrics.leverage,
                    limit_value=self.risk_config.max_leverage,
                )
            )

    def _check_concentration_limits(self, portfolio: Portfolio) -> None:
        if (
            self._metrics.max_venue_exposure_pct
            > self.risk_config.max_venue_exposure_pct
        ):
            self._raise_alert(
                RiskAlert(
                    alert_type=AlertType.CONCENTRATION,
                    level=RiskLevel.MEDIUM,
                    message=f"Max venue exposure {self._metrics.max_venue_exposure_pct:.2f}% exceeds limit {self.risk_config.max_venue_exposure_pct}%",
                    current_value=self._metrics.max_venue_exposure_pct,
                    limit_value=self.risk_config.max_venue_exposure_pct,
                )
            )

        if (
            self._metrics.max_symbol_exposure_pct
            > self.risk_config.max_symbol_exposure_pct
        ):
            self._raise_alert(
                RiskAlert(
                    alert_type=AlertType.CONCENTRATION,
                    level=RiskLevel.MEDIUM,
                    message=f"Max symbol exposure {self._metrics.max_symbol_exposure_pct:.2f}% exceeds limit {self.risk_config.max_symbol_exposure_pct}%",
                    current_value=self._metrics.max_symbol_exposure_pct,
                    limit_value=self.risk_config.max_symbol_exposure_pct,
                )
            )

    def _raise_alert(self, alert: RiskAlert) -> None:
        alert.timestamp = __import__("time").time()
        self._alerts.append(alert)
        self.event_bus.publish(
            Event(
                type=EventType.RISK_ALERT,
                payload=alert,
                source="risk_manager",
            )
        )

    def get_metrics(self) -> RiskMetrics:
        return self._metrics

    def get_alerts(self, since: float = 0) -> list[RiskAlert]:
        return [a for a in self._alerts if a.timestamp >= since]

    def check_order_risk(self, order: Any) -> tuple[bool, str | None]:
        if hasattr(order, "price") and order.price and hasattr(order, "size"):
            notional = order.price * order.size
            if notional > self.risk_config.order_size_limit_usd:
                return (
                    False,
                    f"Order size ${notional} exceeds limit ${self.risk_config.order_size_limit_usd}",
                )

        if self._metrics.current_drawdown > self.risk_config.max_drawdown_pct:
            return False, "Portfolio at max drawdown limit"

        if self._metrics.daily_loss_pct > Decimal("5.0"):
            return False, "Daily loss limit approaching"

        return True, None

    def get_position_limit(
        self, symbol: str, venue: Venue, portfolio: Portfolio
    ) -> Decimal:
        total_value = sum(
            float(bal.total)
            for account in portfolio.accounts.values()
            for bal in account.balances.values()
        ) + sum(
            float(pos.notional)
            for account in portfolio.accounts.values()
            for pos in account.positions.values()
        )

        if total_value == 0:
            return Decimal("0")

        max_notional = (
            Decimal(str(total_value))
            * self.risk_config.max_position_pct
            / Decimal("100")
        )
        return max_notional
