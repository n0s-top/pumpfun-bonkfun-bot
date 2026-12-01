from __future__ import annotations

from collections import deque
from decimal import Decimal
from typing import Any

import numpy as np

from quant.core.data import Order, OrderType, Side, Venue
from quant.core.events import Event
from quant.strategy.base import BaseStrategy, StrategyConfig


class StatArbStrategy(BaseStrategy):
    def __init__(
        self, config: StrategyConfig, event_bus: Any = None, engine: Any = None
    ):
        super().__init__(config, event_bus, engine)
        self.lookback = config.params.get("lookback", 20)
        self.zscore_threshold = Decimal(
            str(config.params.get("zscore_threshold", "2.0"))
        )
        self.max_holding_hours = config.params.get("max_holding_hours", 24)
        self.min_correlation = Decimal(str(config.params.get("min_correlation", "0.7")))
        self.order_size_usd = Decimal(str(config.params.get("order_size_usd", "2000")))

        self._price_history: dict[str, deque] = {}
        self._spread_history: dict[str, deque] = {}
        self._pair_positions: dict[str, dict] = {}
        self._symbol_venues: dict[str, list[Venue]] = {}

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
        self._update_price_history(symbol, venue, mid)

        if symbol not in self._symbol_venues:
            self._symbol_venues[symbol] = []
        if venue not in self._symbol_venues[symbol]:
            self._symbol_venues[symbol].append(venue)

        await self._check_pairs(symbol)

    def _update_price_history(self, symbol: str, venue: Venue, price: Decimal) -> None:
        key = f"{venue.value}_{symbol}"
        if key not in self._price_history:
            self._price_history[key] = deque(maxlen=self.lookback * 2)
        self._price_history[key].append(float(price))

    async def _check_pairs(self, symbol: str) -> None:
        venues = self._symbol_venues.get(symbol, [])
        if len(venues) < 2:
            return

        for i, venue_a in enumerate(venues):
            for venue_b in venues[i + 1 :]:
                await self._check_pair(symbol, venue_a, venue_b)

    async def _check_pair(self, symbol: str, venue_a: Venue, venue_b: Venue) -> None:
        key_a = f"{venue_a.value}_{symbol}"
        key_b = f"{venue_b.value}_{symbol}"

        history_a = self._price_history.get(key_a, [])
        history_b = self._price_history.get(key_b, [])

        if len(history_a) < self.lookback or len(history_b) < self.lookback:
            return

        prices_a = np.array(list(history_a)[-self.lookback :])
        prices_b = np.array(list(history_b)[-self.lookback :])

        spread = prices_a - prices_b
        mean_spread = np.mean(spread)
        std_spread = np.std(spread)

        if std_spread == 0:
            return

        current_spread = spread[-1]
        zscore = (current_spread - mean_spread) / std_spread

        correlation = np.corrcoef(prices_a, prices_b)[0, 1]
        if correlation < float(self.min_correlation):
            return

        pair_key = f"{symbol}_{venue_a.value}_{venue_b.value}"
        position = self._pair_positions.get(pair_key)

        if position is None:
            if zscore > float(self.zscore_threshold):
                await self._open_pair_position(
                    symbol, venue_a, venue_b, "short_a_long_b", zscore
                )
            elif zscore < -float(self.zscore_threshold):
                await self._open_pair_position(
                    symbol, venue_a, venue_b, "long_a_short_b", zscore
                )
        else:
            await self._manage_pair_position(
                pair_key, position, zscore, mean_spread, std_spread
            )

    async def _open_pair_position(
        self, symbol: str, venue_a: Venue, venue_b: Venue, direction: str, zscore: float
    ) -> None:
        price_a = self._price_history[f"{venue_a.value}_{symbol}"][-1]
        price_b = self._price_history[f"{venue_b.value}_{symbol}"][-1]

        size_a = self.order_size_usd / Decimal(str(price_a))
        size_b = self.order_size_usd / Decimal(str(price_b))

        if direction == "short_a_long_b":
            order_a = Order(
                symbol=symbol,
                venue=venue_a,
                side=Side.SELL,
                order_type=OrderType.MARKET,
                size=size_a,
            )
            order_b = Order(
                symbol=symbol,
                venue=venue_b,
                side=Side.BUY,
                order_type=OrderType.MARKET,
                size=size_b,
            )
        else:
            order_a = Order(
                symbol=symbol,
                venue=venue_a,
                side=Side.BUY,
                order_type=OrderType.MARKET,
                size=size_a,
            )
            order_b = Order(
                symbol=symbol,
                venue=venue_b,
                side=Side.SELL,
                order_type=OrderType.MARKET,
                size=size_b,
            )

        self.engine.submit_order(order_a)
        self.engine.submit_order(order_b)

        pair_key = f"{symbol}_{venue_a.value}_{venue_b.value}"
        self._pair_positions[pair_key] = {
            "symbol": symbol,
            "venue_a": venue_a,
            "venue_b": venue_b,
            "direction": direction,
            "entry_zscore": zscore,
            "entry_time": time.time(),
            "size_a": size_a,
            "size_b": size_b,
        }

    async def _manage_pair_position(
        self,
        pair_key: str,
        position: dict,
        zscore: float,
        mean_spread: float,
        std_spread: float,
    ) -> None:
        holding_hours = (time.time() - position["entry_time"]) / 3600

        if holding_hours >= self.max_holding_hours:
            await self._close_pair_position(pair_key, position)
            return

        if position["direction"] == "short_a_long_b" and zscore <= 0:
            await self._close_pair_position(pair_key, position)
        elif position["direction"] == "long_a_short_b" and zscore >= 0:
            await self._close_pair_position(pair_key, position)

    async def _close_pair_position(self, pair_key: str, position: dict) -> None:
        symbol = position["symbol"]
        venue_a = position["venue_a"]
        venue_b = position["venue_b"]
        direction = position["direction"]
        size_a = position["size_a"]
        size_b = position["size_b"]

        if direction == "short_a_long_b":
            order_a = Order(
                symbol=symbol,
                venue=venue_a,
                side=Side.BUY,
                order_type=OrderType.MARKET,
                size=size_a,
            )
            order_b = Order(
                symbol=symbol,
                venue=venue_b,
                side=Side.SELL,
                order_type=OrderType.MARKET,
                size=size_b,
            )
        else:
            order_a = Order(
                symbol=symbol,
                venue=venue_a,
                side=Side.SELL,
                order_type=OrderType.MARKET,
                size=size_a,
            )
            order_b = Order(
                symbol=symbol,
                venue=venue_b,
                side=Side.BUY,
                order_type=OrderType.MARKET,
                size=size_b,
            )

        self.engine.submit_order(order_a)
        self.engine.submit_order(order_b)

        del self._pair_positions[pair_key]

    async def on_fill(self, event: Event) -> None:
        pass

    async def on_order_update(self, event: Event) -> None:
        pass


import time
