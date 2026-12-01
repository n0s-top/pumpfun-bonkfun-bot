from __future__ import annotations

from collections import deque
from decimal import Decimal
from typing import Any

import numpy as np

from quant.core.data import Order, OrderType, Side, Venue
from quant.core.events import Event
from quant.strategy.base import BaseStrategy, StrategyConfig


class MomentumStrategy(BaseStrategy):
    def __init__(
        self, config: StrategyConfig, event_bus: Any = None, engine: Any = None
    ):
        super().__init__(config, event_bus, engine)
        self.lookback = config.params.get("lookback", 60)
        self.momentum_threshold = Decimal(
            str(config.params.get("momentum_threshold", "0.02"))
        )
        self.trailing_stop_pct = Decimal(
            str(config.params.get("trailing_stop_pct", "1.5"))
        )
        self.order_size_usd = Decimal(str(config.params.get("order_size_usd", "3000")))
        self.max_holding_hours = config.params.get("max_holding_hours", 48)

        self._price_history: dict[str, deque] = {}
        self._volume_history: dict[str, deque] = {}
        self._positions_tracking: dict[str, dict] = {}
        self._high_water_mark: dict[str, Decimal] = {}
        self._low_water_mark: dict[str, Decimal] = {}

    async def on_market_data(self, event: Event) -> None:
        from quant.core.data import MarketSnapshot

        snapshot = event.payload
        if not isinstance(snapshot, MarketSnapshot):
            return

        symbol = snapshot.symbol
        venue = snapshot.venue

        if not self.can_trade(symbol, venue):
            return

        if not snapshot.orderbook or not snapshot.orderbook.mid_price:
            return

        mid = snapshot.orderbook.mid_price
        volume = (
            sum(t.size for t in snapshot.recent_trades[-10:])
            if snapshot.recent_trades
            else Decimal("0")
        )

        self._update_history(symbol, venue, mid, volume)
        await self._check_momentum(symbol, venue)
        self._manage_exits(symbol, venue)

    def _update_history(
        self, symbol: str, venue: Venue, price: Decimal, volume: Decimal
    ) -> None:
        key = f"{venue.value}_{symbol}"
        if key not in self._price_history:
            self._price_history[key] = deque(maxlen=self.lookback * 2)
            self._volume_history[key] = deque(maxlen=self.lookback * 2)
        self._price_history[key].append(float(price))
        self._volume_history[key].append(float(volume))

    async def _check_momentum(self, symbol: str, venue: Venue) -> None:
        key = f"{venue.value}_{symbol}"
        prices = self._price_history.get(key, [])

        if len(prices) < self.lookback:
            return

        price_array = np.array(list(prices)[-self.lookback :])
        returns = np.diff(price_array) / price_array[:-1]
        momentum = np.mean(returns[-10:]) * 100

        position = self.get_position(symbol, venue)

        if position is None:
            if momentum > float(self.momentum_threshold):
                await self._enter_long(symbol, venue, float(prices[-1]))
            elif momentum < -float(self.momentum_threshold):
                await self._enter_short(symbol, venue, float(prices[-1]))
        else:
            self._update_trailing_stop(symbol, venue, float(prices[-1]))

    async def _enter_long(self, symbol: str, venue: Venue, price: float) -> None:
        size = self.order_size_usd / Decimal(str(price))
        order = Order(
            symbol=symbol,
            venue=venue,
            side=Side.BUY,
            order_type=OrderType.MARKET,
            size=size,
        )
        self.engine.submit_order(order)

        key = f"{venue.value}_{symbol}"
        self._positions_tracking[key] = {
            "side": "long",
            "entry_price": Decimal(str(price)),
            "entry_time": __import__("time").time(),
            "trailing_stop": Decimal(str(price))
            * (Decimal("1") - self.trailing_stop_pct / Decimal("100")),
        }
        self._high_water_mark[key] = Decimal(str(price))

    async def _enter_short(self, symbol: str, venue: Venue, price: float) -> None:
        size = self.order_size_usd / Decimal(str(price))
        order = Order(
            symbol=symbol,
            venue=venue,
            side=Side.SELL,
            order_type=OrderType.MARKET,
            size=size,
        )
        self.engine.submit_order(order)

        key = f"{venue.value}_{symbol}"
        self._positions_tracking[key] = {
            "side": "short",
            "entry_price": Decimal(str(price)),
            "entry_time": __import__("time").time(),
            "trailing_stop": Decimal(str(price))
            * (Decimal("1") + self.trailing_stop_pct / Decimal("100")),
        }
        self._low_water_mark[key] = Decimal(str(price))

    def _update_trailing_stop(self, symbol: str, venue: Venue, price: float) -> None:
        key = f"{venue.value}_{symbol}"
        tracking = self._positions_tracking.get(key)
        if not tracking:
            return

        current_price = Decimal(str(price))

        if tracking["side"] == "long":
            if current_price > self._high_water_mark.get(key, current_price):
                self._high_water_mark[key] = current_price
                tracking["trailing_stop"] = current_price * (
                    Decimal("1") - self.trailing_stop_pct / Decimal("100")
                )
        elif current_price < self._low_water_mark.get(key, current_price):
            self._low_water_mark[key] = current_price
            tracking["trailing_stop"] = current_price * (
                Decimal("1") + self.trailing_stop_pct / Decimal("100")
            )

    def _manage_exits(self, symbol: str, venue: Venue) -> None:
        key = f"{venue.value}_{symbol}"
        tracking = self._positions_tracking.get(key)
        if not tracking:
            return

        position = self.get_position(symbol, venue)
        if not position:
            self._positions_tracking.pop(key, None)
            self._high_water_mark.pop(key, None)
            self._low_water_mark.pop(key, None)
            return

        current_price = position.mark_price
        holding_hours = (__import__("time").time() - tracking["entry_time"]) / 3600

        should_exit = False
        if tracking["side"] == "long" and current_price <= tracking["trailing_stop"]:
            should_exit = True
        elif tracking["side"] == "short" and current_price >= tracking["trailing_stop"]:
            should_exit = True

        if holding_hours >= self.max_holding_hours:
            should_exit = True

        if should_exit:
            self._exit_position(symbol, venue, tracking["side"])

    def _exit_position(self, symbol: str, venue: Venue, side: str) -> None:
        position = self.get_position(symbol, venue)
        if not position:
            return

        exit_side = Side.SELL if side == "long" else Side.BUY
        order = Order(
            symbol=symbol,
            venue=venue,
            side=exit_side,
            order_type=OrderType.MARKET,
            size=position.size,
            reduce_only=True,
        )
        self.engine.submit_order(order)

        key = f"{venue.value}_{symbol}"
        self._positions_tracking.pop(key, None)
        self._high_water_mark.pop(key, None)
        self._low_water_mark.pop(key, None)

    async def on_fill(self, event: Event) -> None:
        pass

    async def on_order_update(self, event: Event) -> None:
        pass
