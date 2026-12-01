from __future__ import annotations

from decimal import Decimal
from typing import Any

from quant.core.data import Order, OrderType, Side, Venue
from quant.core.engine import Component
from quant.core.events import Event, EventType
from quant.strategy.base import BaseStrategy, Signal, SignalType, StrategyConfig


class SnipingSignalStrategy(BaseStrategy):
    def __init__(
        self, config: StrategyConfig, event_bus: Any = None, engine: Any = None
    ):
        super().__init__(config, event_bus, engine)
        self.min_liquidity_usd = Decimal(
            str(config.params.get("min_liquidity_usd", "10000"))
        )
        self.max_age_seconds = config.params.get("max_age_seconds", 300)
        self.buy_amount_sol = Decimal(str(config.params.get("buy_amount_sol", "0.01")))
        self.slippage_bps = config.params.get("slippage_bps", 100)
        self.take_profit_pct = Decimal(str(config.params.get("take_profit_pct", "50")))
        self.stop_loss_pct = Decimal(str(config.params.get("stop_loss_pct", "20")))
        self.max_hold_seconds = config.params.get("max_hold_seconds", 3600)

        self._pending_tokens: dict[str, dict] = {}
        self._active_positions: dict[str, dict] = {}

    async def on_market_data(self, event: Event) -> None:
        pass

    async def on_fill(self, event: Event) -> None:
        pass

    async def on_order_update(self, event: Event) -> None:
        pass

    async def on_new_token(self, event: Event) -> None:
        token_data = event.payload
        mint = token_data.get("mint")
        if not mint:
            return

        if mint in self._pending_tokens or mint in self._active_positions:
            return

        liquidity = Decimal(str(token_data.get("liquidity_usd", "0")))
        if liquidity < self.min_liquidity_usd:
            return

        age = token_data.get("age_seconds", 0)
        if age > self.max_age_seconds:
            return

        self._pending_tokens[mint] = {
            "mint": mint,
            "symbol": token_data.get("symbol", ""),
            "name": token_data.get("name", ""),
            "liquidity_usd": liquidity,
            "creator": token_data.get("creator", ""),
            "timestamp": token_data.get("timestamp", 0),
            "source": token_data.get("source", "unknown"),
        }

        signal = Signal(
            symbol=mint,
            venue=Venue.JUPITER,
            signal_type=SignalType.LONG,
            strength=Decimal("1.0"),
            size=self.buy_amount_sol,
            metadata={
                "token_data": self._pending_tokens[mint],
                "slippage_bps": self.slippage_bps,
                "take_profit_pct": str(self.take_profit_pct),
                "stop_loss_pct": str(self.stop_loss_pct),
                "max_hold_seconds": self.max_hold_seconds,
            },
        )
        self.generate_signal(signal)

    async def on_signal_execute(self, event: Event) -> None:
        signal = event.payload
        if signal.strategy_name != self.config.name:
            return

        mint = signal.symbol
        token_info = self._pending_tokens.pop(mint, None)
        if not token_info:
            return

        order = Order(
            symbol=mint,
            venue=signal.venue,
            side=Side.BUY,
            order_type=OrderType.MARKET,
            size=signal.size or self.buy_amount_sol,
            metadata={
                "sniping_token": True,
                "token_info": token_info,
                "take_profit_pct": signal.metadata.get("take_profit_pct"),
                "stop_loss_pct": signal.metadata.get("stop_loss_pct"),
                "max_hold_seconds": signal.metadata.get("max_hold_seconds"),
            },
        )

        self._active_positions[mint] = {
            "entry_price": signal.price,
            "entry_time": signal.timestamp,
            "take_profit_pct": Decimal(
                str(signal.metadata.get("take_profit_pct", "50"))
            ),
            "stop_loss_pct": Decimal(str(signal.metadata.get("stop_loss_pct", "20"))),
            "max_hold_seconds": signal.metadata.get("max_hold_seconds", 3600),
        }

        self.engine.submit_order(order)

    async def on_position_update(self, event: Event) -> None:
        pass


class SnipingIntegration(Component):
    def __init__(self, config: Any, engine: Any, event_bus: Any = None):
        super().__init__("sniping_integration", event_bus)
        self.config = config
        self.engine = engine

    async def start(self) -> None:
        self.event_bus.subscribe(EventType.MARKET_DATA, self._on_market_data)
        self.event_bus.subscribe(EventType.FILL, self._on_fill)

    async def stop(self) -> None:
        pass

    def _on_market_data(self, event: Event) -> None:
        from quant.core.data import MarketSnapshot

        snapshot = event.payload
        if isinstance(snapshot, MarketSnapshot):
            pass

    def _on_fill(self, event: Event) -> None:
        pass


def create_sniping_strategy(config: dict) -> StrategyConfig:
    return StrategyConfig(
        name="sniping",
        enabled=config.get("enabled", True),
        symbols=[],
        venues=["jupiter", "raydium"],
        params={
            "min_liquidity_usd": config.get("min_liquidity_usd", 10000),
            "max_age_seconds": config.get("max_age_seconds", 300),
            "buy_amount_sol": config.get("buy_amount_sol", 0.01),
            "slippage_bps": config.get("slippage_bps", 100),
            "take_profit_pct": config.get("take_profit_pct", 50),
            "stop_loss_pct": config.get("stop_loss_pct", 20),
            "max_hold_seconds": config.get("max_hold_seconds", 3600),
        },
        risk_budget_pct=Decimal(str(config.get("risk_budget_pct", "20.0"))),
    )
