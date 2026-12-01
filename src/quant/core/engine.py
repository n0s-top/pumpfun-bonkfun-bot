from __future__ import annotations

import asyncio
import signal
import time
from abc import ABC, abstractmethod
from contextlib import asynccontextmanager
from dataclasses import dataclass
from enum import Enum
from typing import Any

from quant.core.data import (
    Account,
    Fill,
    Order,
    OrderStatus,
    Portfolio,
    Position,
    Venue,
)
from quant.core.events import Event, EventBus, EventType, get_event_bus


class EngineState(Enum):
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    STOPPING = "stopping"
    ERROR = "error"


@dataclass
class EngineMetrics:
    start_time: float = 0.0
    events_processed: int = 0
    orders_submitted: int = 0
    orders_filled: int = 0
    orders_rejected: int = 0
    total_pnl: float = 0.0
    last_update: float = 0.0
    errors: int = 0


class Component(ABC):
    def __init__(self, name: str, event_bus: EventBus | None = None):
        self.name = name
        self.event_bus = event_bus or get_event_bus()
        self._running = False
        self._tasks: list[asyncio.Task] = []

    @abstractmethod
    async def start(self) -> None:
        pass

    @abstractmethod
    async def stop(self) -> None:
        pass

    def _create_task(self, coro) -> asyncio.Task:
        task = asyncio.create_task(coro)
        self._tasks.append(task)
        return task

    async def _wait_tasks(self) -> None:
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
            self._tasks.clear()


class QuantEngine:
    def __init__(self, config: Any = None, event_bus: EventBus | None = None):
        self.config = config
        self.event_bus = event_bus or get_event_bus()
        self.state = EngineState.STOPPED
        self.metrics = EngineMetrics()
        self._components: dict[str, Component] = {}
        self._shutdown_event = asyncio.Event()
        self._main_task: asyncio.Task | None = None
        self.portfolio = Portfolio()
        self._signal_handlers_installed = False

    def register_component(self, component: Component) -> None:
        self._components[component.name] = component

    def get_component(self, name: str) -> Component | None:
        return self._components.get(name)

    async def start(self) -> None:
        if self.state != EngineState.STOPPED:
            return

        self.state = EngineState.STARTING
        self.metrics.start_time = time.time()

        self._install_signal_handlers()

        for component in self._components.values():
            try:
                await component.start()
            except Exception as e:
                self.state = EngineState.ERROR
                raise RuntimeError(
                    f"Failed to start component {component.name}: {e}"
                ) from e

        self.state = EngineState.RUNNING
        self._main_task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        if self.state in (EngineState.STOPPED, EngineState.STOPPING):
            return

        self.state = EngineState.STOPPING
        self._shutdown_event.set()

        if self._main_task:
            self._main_task.cancel()
            try:
                await self._main_task
            except asyncio.CancelledError:
                pass

        for component in reversed(list(self._components.values())):
            try:
                await component.stop()
            except Exception:
                pass

        self.state = EngineState.STOPPED

    async def _run_loop(self) -> None:
        while self.state == EngineState.RUNNING:
            try:
                await asyncio.sleep(1.0)
                self.metrics.last_update = time.time()
            except asyncio.CancelledError:
                break
            except Exception:
                self.metrics.errors += 1

    def _install_signal_handlers(self) -> None:
        if self._signal_handlers_installed:
            return
        try:
            loop = asyncio.get_running_loop()
            for sig in (signal.SIGTERM, signal.SIGINT):
                loop.add_signal_handler(sig, lambda: asyncio.create_task(self.stop()))
            self._signal_handlers_installed = True
        except NotImplementedError:
            pass

    def submit_order(self, order: Order) -> str:
        self.metrics.orders_submitted += 1
        event = Event(
            type=EventType.ORDER,
            payload=order,
            source=self.__class__.__name__,
        )
        self.event_bus.publish(event)
        return order.client_order_id

    def cancel_order(self, client_order_id: str) -> None:
        event = Event(
            type=EventType.ORDER,
            payload={"action": "cancel", "client_order_id": client_order_id},
            source=self.__class__.__name__,
        )
        self.event_bus.publish(event)

    def on_fill(self, fill: Fill) -> None:
        self.metrics.orders_filled += 1
        self._update_position(fill)
        event = Event(
            type=EventType.FILL,
            payload=fill,
            source=self.__class__.__name__,
        )
        self.event_bus.publish(event)

    def on_order_update(self, order: Order) -> None:
        if order.status == OrderStatus.REJECTED:
            self.metrics.orders_rejected += 1
        elif order.status == OrderStatus.FILLED:
            self.metrics.orders_filled += 1

        event = Event(
            type=EventType.ORDER_UPDATE,
            payload=order,
            source=self.__class__.__name__,
        )
        self.event_bus.publish(event)

    def _update_position(self, fill: Fill) -> None:
        account = self.portfolio.accounts.setdefault(
            fill.venue, Account(venue=fill.venue)
        )
        pos_key = fill.symbol
        position = account.positions.get(pos_key)

        if position is None:
            position = Position(
                symbol=fill.symbol,
                venue=fill.venue,
                side=fill.side,
                size=fill.size,
                entry_price=fill.price,
                mark_price=fill.price,
                timestamp=fill.timestamp,
            )
            account.positions[pos_key] = position
        else:
            if position.side == fill.side:
                total_cost = (
                    position.size * position.entry_price + fill.size * fill.price
                )
                position.size += fill.size
                position.entry_price = total_cost / position.size
            elif fill.size >= position.size:
                realized = (fill.price - position.entry_price) * position.size
                if position.side == Side.SELL:
                    realized = -realized
                position.realized_pnl += realized
                position.size = fill.size - position.size
                position.side = fill.side
                position.entry_price = fill.price
            else:
                realized = (fill.price - position.entry_price) * fill.size
                if position.side == Side.SELL:
                    realized = -realized
                position.realized_pnl += realized
                position.size -= fill.size

            position.mark_price = fill.price
            position.timestamp = fill.timestamp

    def update_mark_prices(self, prices: dict[str, dict[Venue, Decimal]]) -> None:
        for symbol, venue_prices in prices.items():
            for venue, price in venue_prices.items():
                account = self.portfolio.accounts.get(venue)
                if account:
                    position = account.positions.get(symbol)
                    if position:
                        position.mark_price = price
                        position.unrealized_pnl = (
                            (price - position.entry_price) * position.size
                            if position.side == Side.BUY
                            else (position.entry_price - price) * position.size
                        )

    def get_metrics(self) -> EngineMetrics:
        return self.metrics


@asynccontextmanager
async def create_engine(config: Any = None, components: list[Component] | None = None):
    engine = QuantEngine(config)
    if components:
        for comp in components:
            engine.register_component(comp)
    try:
        await engine.start()
        yield engine
    finally:
        await engine.stop()
