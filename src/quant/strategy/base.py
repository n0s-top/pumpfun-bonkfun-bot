from __future__ import annotations

import time
from abc import abstractmethod
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import uuid4

from quant.core.data import Position, Venue
from quant.core.engine import Component
from quant.core.events import Event, EventType


class SignalType(Enum):
    LONG = "long"
    SHORT = "short"
    CLOSE_LONG = "close_long"
    CLOSE_SHORT = "close_short"
    HOLD = "hold"


@dataclass
class Signal:
    symbol: str
    venue: Venue
    signal_type: SignalType
    strength: Decimal
    price: Decimal | None = None
    size: Decimal | None = None
    stop_loss: Decimal | None = None
    take_profit: Decimal | None = None
    timestamp: float = field(default_factory=time.time)
    strategy_name: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    signal_id: str = field(default_factory=lambda: str(uuid4()))


class StrategyState(Enum):
    STOPPED = "stopped"
    INITIALIZING = "initializing"
    RUNNING = "running"
    PAUSED = "paused"
    ERROR = "error"


@dataclass
class StrategyConfig:
    name: str
    enabled: bool = True
    symbols: list[str] = field(default_factory=list)
    venues: list[str] = field(default_factory=list)
    params: dict[str, Any] = field(default_factory=dict)
    risk_budget_pct: Decimal = Decimal("100.0")
    max_positions: int = 5
    signal_threshold: Decimal = Decimal("0.0")


class BaseStrategy(Component):
    def __init__(
        self, config: StrategyConfig, event_bus: Any = None, engine: Any = None
    ):
        super().__init__(config.name, event_bus)
        self.config = config
        self.engine = engine
        self.state = StrategyState.STOPPED
        self._positions: dict[str, Position] = {}
        self._signals_generated = 0
        self._last_signal_time: dict[str, float] = {}

    @abstractmethod
    async def on_market_data(self, event: Event) -> None:
        pass

    @abstractmethod
    async def on_fill(self, event: Event) -> None:
        pass

    @abstractmethod
    async def on_order_update(self, event: Event) -> None:
        pass

    def generate_signal(self, signal: Signal) -> None:
        signal.strategy_name = self.config.name
        self._signals_generated += 1
        self._last_signal_time[signal.symbol] = signal.timestamp
        self.event_bus.publish(
            Event(
                type=EventType.SIGNAL,
                payload=signal,
                source=self.config.name,
            )
        )

    def can_trade(self, symbol: str, venue: Venue) -> bool:
        if not self.config.enabled:
            return False
        if self.config.symbols and symbol not in self.config.symbols:
            return False
        if self.config.venues and venue.value not in self.config.venues:
            return False
        if len(self._positions) >= self.config.max_positions:
            return False
        return True

    def get_position(self, symbol: str, venue: Venue) -> Position | None:
        return self._positions.get(f"{venue.value}_{symbol}")

    def update_position(self, position: Position) -> None:
        self._positions[f"{position.venue.value}_{position.symbol}"] = position

    def remove_position(self, symbol: str, venue: Venue) -> None:
        self._positions.pop(f"{venue.value}_{symbol}", None)

    async def start(self) -> None:
        self.state = StrategyState.INITIALIZING
        await self._initialize()
        self.state = StrategyState.RUNNING
        self._subscribe_events()

    async def stop(self) -> None:
        self.state = StrategyState.STOPPED
        self._unsubscribe_events()

    def _subscribe_events(self) -> None:
        self.event_bus.subscribe(EventType.MARKET_DATA, self._on_market_data_wrapper)
        self.event_bus.subscribe(EventType.FILL, self._on_fill_wrapper)
        self.event_bus.subscribe(EventType.ORDER_UPDATE, self._on_order_update_wrapper)
        self.event_bus.subscribe(EventType.NEW_TOKEN, self._on_new_token_wrapper)

    def _unsubscribe_events(self) -> None:
        pass

    async def _on_market_data_wrapper(self, event: Event) -> None:
        if self.state == StrategyState.RUNNING:
            await self.on_market_data(event)

    async def _on_fill_wrapper(self, event: Event) -> None:
        if self.state == StrategyState.RUNNING:
            await self.on_fill(event)

    async def _on_order_update_wrapper(self, event: Event) -> None:
        if self.state == StrategyState.RUNNING:
            await self.on_order_update(event)

    async def _on_new_token_wrapper(self, event: Event) -> None:
        if self.state == StrategyState.RUNNING:
            await self.on_new_token(event)

    async def _initialize(self) -> None:
        pass

    async def on_new_token(self, _event: Event) -> None:
        """Mã thông báo pump.fun mới được phát hiện; override trong subclass."""
        return


class StrategyManager(Component):
    def __init__(self, config: Any, engine: Any, event_bus: Any = None):
        super().__init__("strategy_manager", event_bus)
        self.config = config
        self.engine = engine
        self._strategies: dict[str, BaseStrategy] = {}

    def register_strategy(self, strategy: BaseStrategy) -> None:
        self._strategies[strategy.config.name] = strategy

    def get_strategy(self, name: str) -> BaseStrategy | None:
        return self._strategies.get(name)

    async def start(self) -> None:
        for strategy_config in self.config.strategies:
            if not strategy_config.enabled:
                continue
            strategy = await self._create_strategy(strategy_config)
            if strategy:
                self.register_strategy(strategy)
                await strategy.start()

        self.event_bus.subscribe(EventType.SIGNAL, self._on_signal)

    async def stop(self) -> None:
        for strategy in self._strategies.values():
            await strategy.stop()

    async def _create_strategy(self, config: StrategyConfig) -> BaseStrategy | None:
        from quant.strategy.market_making import MarketMakingStrategy
        from quant.strategy.momentum import MomentumStrategy
        from quant.strategy.smart_money import SmartMoneyCopyStrategy
        from quant.strategy.stat_arb import StatArbStrategy

        strategy_map = {
            "market_making": MarketMakingStrategy,
            "smart_money_copy": SmartMoneyCopyStrategy,
            "stat_arb": StatArbStrategy,
            "momentum": MomentumStrategy,
        }

        strategy_class = strategy_map.get(config.name.lower())
        if not strategy_class:
            return None

        return strategy_class(config, self.event_bus, self.engine)

    async def _on_signal(self, event: Event) -> None:
        signal = event.payload
        if self.engine and hasattr(self.engine, "submit_order"):
            pass
