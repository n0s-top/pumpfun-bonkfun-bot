from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from quant.core.data import (
    FundingRate,
    MarketSnapshot,
    OrderBook,
    PriceLevel,
    Trade,
    Venue,
)
from quant.core.engine import Component
from quant.core.events import Event, EventType, get_event_bus


@dataclass
class MarketDataConfig:
    symbol: str
    venue: Venue
    orderbook_depth: int = 20
    trade_history_limit: int = 1000
    update_interval_ms: int = 100


class MarketDataAdapter(ABC):
    def __init__(self, config: MarketDataConfig, event_bus: Any = None):
        self.config = config
        self.event_bus = event_bus or get_event_bus()
        self._running = False
        self._orderbook: OrderBook | None = None
        self._trades: deque = deque(maxlen=config.trade_history_limit)
        self._funding_rate: FundingRate | None = None
        self._last_update = 0.0

    @abstractmethod
    async def connect(self) -> None:
        pass

    @abstractmethod
    async def disconnect(self) -> None:
        pass

    @abstractmethod
    async def subscribe_orderbook(self) -> None:
        pass

    @abstractmethod
    async def subscribe_trades(self) -> None:
        pass

    @abstractmethod
    async def subscribe_funding_rate(self) -> None:
        pass

    def get_orderbook(self) -> OrderBook | None:
        return self._orderbook

    def get_recent_trades(self, limit: int = 100) -> list[Trade]:
        return list(self._trades)[-limit:]

    def get_funding_rate(self) -> FundingRate | None:
        return self._funding_rate

    def get_snapshot(self) -> MarketSnapshot:
        return MarketSnapshot(
            symbol=self.config.symbol,
            venue=self.config.venue,
            orderbook=self._orderbook,
            recent_trades=list(self._trades)[-100:],
            funding_rate=self._funding_rate,
            timestamp=self._last_update,
        )

    def _update_orderbook(
        self,
        bids: list[tuple[Decimal, Decimal]],
        asks: list[tuple[Decimal, Decimal]],
        timestamp: float,
        sequence: int = 0,
    ) -> None:
        self._orderbook = OrderBook(
            symbol=self.config.symbol,
            venue=self.config.venue,
            bids=[
                PriceLevel(price=p, size=s)
                for p, s in bids[: self.config.orderbook_depth]
            ],
            asks=[
                PriceLevel(price=p, size=s)
                for p, s in asks[: self.config.orderbook_depth]
            ],
            timestamp=timestamp,
            sequence=sequence,
        )
        self._last_update = timestamp
        self.event_bus.publish(
            Event(
                type=EventType.ORDER_BOOK_UPDATE,
                payload=self._orderbook,
                source=f"{self.config.venue.value}_{self.config.symbol}",
            )
        )

    def _add_trade(self, trade: Trade) -> None:
        self._trades.append(trade)
        self.event_bus.publish(
            Event(
                type=EventType.TRADE,
                payload=trade,
                source=f"{self.config.venue.value}_{self.config.symbol}",
            )
        )

    def _update_funding_rate(self, funding_rate: FundingRate) -> None:
        self._funding_rate = funding_rate
        self.event_bus.publish(
            Event(
                type=EventType.FUNDING_RATE,
                payload=funding_rate,
                source=f"{self.config.venue.value}_{self.config.symbol}",
            )
        )


class MarketDataManager(Component):
    def __init__(self, config: Any, event_bus: Any = None):
        super().__init__("market_data", event_bus)
        self.config = config
        self._adapters: dict[str, MarketDataAdapter] = {}
        self._update_tasks: dict[str, asyncio.Task] = {}

    async def start(self) -> None:
        self._running = True
        for symbol in self.config.market_data.symbols:
            for venue_name, venue_config in self.config.market_data.venues.items():
                if not venue_config.enabled:
                    continue
                venue = Venue(venue_name)
                adapter = await self._create_adapter(symbol, venue, venue_config)
                if adapter:
                    key = f"{venue.value}_{symbol}"
                    self._adapters[key] = adapter
                    await adapter.connect()
                    self._update_tasks[key] = asyncio.create_task(
                        self._update_loop(key)
                    )

    async def stop(self) -> None:
        self._running = False
        for task in self._update_tasks.values():
            task.cancel()
        await asyncio.gather(*self._update_tasks.values(), return_exceptions=True)
        for adapter in self._adapters.values():
            await adapter.disconnect()

    async def _create_adapter(
        self, symbol: str, venue: Venue, venue_config: Any
    ) -> MarketDataAdapter | None:
        from quant.market_data.adapters.drift import DriftAdapter
        from quant.market_data.adapters.jupiter import JupiterAdapter
        from quant.market_data.adapters.orca import OrcaAdapter
        from quant.market_data.adapters.phoenix import PhoenixAdapter
        from quant.market_data.adapters.raydium import RaydiumAdapter

        adapter_map = {
            Venue.JUPITER: JupiterAdapter,
            Venue.ORCA: OrcaAdapter,
            Venue.RAYDIUM_CLMM: RaydiumAdapter,
            Venue.RAYDIUM_CPMM: RaydiumAdapter,
            Venue.PHOENIX: PhoenixAdapter,
            Venue.DRIFT: DriftAdapter,
        }

        adapter_class = adapter_map.get(venue)
        if not adapter_class:
            return None

        md_config = MarketDataConfig(
            symbol=symbol,
            venue=venue,
            orderbook_depth=self.config.market_data.orderbook_depth,
            trade_history_limit=self.config.market_data.trade_history_limit,
            update_interval_ms=self.config.market_data.update_interval_ms,
        )
        return adapter_class(md_config, venue_config, self.event_bus)

    async def _update_loop(self, key: str) -> None:
        adapter = self._adapters[key]
        interval = adapter.config.update_interval_ms / 1000.0
        while self._running:
            try:
                await asyncio.sleep(interval)
                snapshot = adapter.get_snapshot()
                self.event_bus.publish(
                    Event(
                        type=EventType.MARKET_DATA,
                        payload=snapshot,
                        source=key,
                    )
                )
            except asyncio.CancelledError:
                break
            except Exception:
                pass

    def get_adapter(self, venue: Venue, symbol: str) -> MarketDataAdapter | None:
        return self._adapters.get(f"{venue.value}_{symbol}")

    def get_all_snapshots(self) -> dict[str, MarketSnapshot]:
        return {key: adapter.get_snapshot() for key, adapter in self._adapters.items()}
