from __future__ import annotations

import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Generic, TypeVar
from uuid import uuid4


class EventType(Enum):
    MARKET_DATA = "market_data"
    ORDER_BOOK_UPDATE = "order_book_update"
    TRADE = "trade"
    NEW_TOKEN = "new_token"
    FUNDING_RATE = "funding_rate"
    SIGNAL = "signal"
    ORDER = "order"
    ORDER_UPDATE = "order_update"
    FILL = "fill"
    POSITION_UPDATE = "position_update"
    RISK_ALERT = "risk_alert"
    PORTFOLIO_UPDATE = "portfolio_update"
    STRATEGY_START = "strategy_start"
    STRATEGY_STOP = "strategy_stop"
    BACKTEST_START = "backtest_start"
    BACKTEST_END = "backtest_end"


T = TypeVar("T")


@dataclass
class Event(Generic[T]):
    type: EventType
    payload: T
    timestamp: float = field(default_factory=time.time)
    source: str = ""
    event_id: str = field(default_factory=lambda: str(uuid4()))
    metadata: dict[str, Any] = field(default_factory=dict)


class EventBus:
    def __init__(self):
        self._subscribers: dict[EventType, list[Callable[[Event], None]]] = {}
        self._wildcard_subscribers: list[Callable[[Event], None]] = []

    def subscribe(
        self, event_type: EventType, callback: Callable[[Event], None]
    ) -> None:
        if event_type not in self._subscribers:
            self._subscribers[event_type] = []
        self._subscribers[event_type].append(callback)

    def subscribe_all(self, callback: Callable[[Event], None]) -> None:
        self._wildcard_subscribers.append(callback)

    def publish(self, event: Event) -> None:
        for cb in self._subscribers.get(event.type, []):
            try:
                cb(event)
            except Exception:
                pass
        for cb in self._wildcard_subscribers:
            try:
                cb(event)
            except Exception:
                pass

    async def publish_async(self, event: Event) -> None:
        for cb in self._subscribers.get(event.type, []):
            try:
                if hasattr(cb, "__await__"):
                    await cb(event)
                else:
                    cb(event)
            except Exception:
                pass
        for cb in self._wildcard_subscribers:
            try:
                if hasattr(cb, "__await__"):
                    await cb(event)
                else:
                    cb(event)
            except Exception:
                pass


class EventHandler(ABC):
    @abstractmethod
    def handle(self, event: Event) -> None:
        pass


_global_bus: EventBus | None = None


def get_event_bus() -> EventBus:
    global _global_bus
    if _global_bus is None:
        _global_bus = EventBus()
    return _global_bus


def set_event_bus(bus: EventBus) -> None:
    global _global_bus
    _global_bus = bus
