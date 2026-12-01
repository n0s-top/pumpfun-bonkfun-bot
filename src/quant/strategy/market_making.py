from __future__ import annotations

from decimal import Decimal
from typing import Any

from quant.core.data import Order, OrderType, Side, Venue
from quant.core.events import Event
from quant.strategy.base import BaseStrategy, StrategyConfig


class MarketMakingStrategy(BaseStrategy):
    def __init__(
        self, config: StrategyConfig, event_bus: Any = None, engine: Any = None
    ):
        super().__init__(config, event_bus, engine)
        self.spread_bps = Decimal(str(config.params.get("spread_bps", "20")))
        self.order_size_usd = Decimal(str(config.params.get("order_size_usd", "1000")))
        self.max_orders = config.params.get("max_orders", 5)
        self.min_spread_bps = Decimal(str(config.params.get("min_spread_bps", "5")))
        self.inventory_target = Decimal(str(config.params.get("inventory_target", "0")))
        self.max_inventory_usd = Decimal(
            str(config.params.get("max_inventory_usd", "5000"))
        )
        self._active_orders: dict[str, list[str]] = {}
        self._last_quote_time: dict[str, float] = {}

    async def on_market_data(self, event: Event) -> None:
        from quant.core.data import MarketSnapshot

        snapshot = event.payload
        if not isinstance(snapshot, MarketSnapshot):
            return

        symbol = snapshot.symbol
        venue = snapshot.venue

        if not self.can_trade(symbol, venue):
            return

        if not snapshot.orderbook:
            return

        ob = snapshot.orderbook
        if not ob.best_bid or not ob.best_ask:
            return

        spread = ob.spread
        spread_bps = ob.spread_bps

        if not spread_bps or spread_bps < self.min_spread_bps:
            return

        mid = ob.mid_price
        if not mid:
            return

        position = self.get_position(symbol, venue)
        inventory_value = Decimal("0")
        if position:
            inventory_value = position.size * position.mark_price
            if position.side == Side.SELL:
                inventory_value = -inventory_value

        half_spread = (self.spread_bps / 20000) * mid
        bid_price = mid - half_spread
        ask_price = mid + half_spread

        skew = (
            inventory_value / self.max_inventory_usd
            if self.max_inventory_usd > 0
            else Decimal("0")
        )
        skew_adjustment = skew * half_spread * Decimal("2")
        bid_price -= skew_adjustment
        ask_price -= skew_adjustment

        order_size = self.order_size_usd / mid

        if position is None or position.size < self.max_inventory_usd / mid:
            bid_order = Order(
                symbol=symbol,
                venue=venue,
                side=Side.BUY,
                order_type=OrderType.LIMIT,
                size=order_size,
                price=bid_price,
                post_only=True,
            )
            self.engine.submit_order(bid_order)
            self._track_order(symbol, venue, bid_order.client_order_id)

        if position is None or position.size > -self.max_inventory_usd / mid:
            ask_order = Order(
                symbol=symbol,
                venue=venue,
                side=Side.SELL,
                order_type=OrderType.LIMIT,
                size=order_size,
                price=ask_price,
                post_only=True,
            )
            self.engine.submit_order(ask_order)
            self._track_order(symbol, venue, ask_order.client_order_id)

    async def on_fill(self, event: Event) -> None:
        from quant.core.data import Fill

        fill = event.payload
        if not isinstance(fill, Fill):
            return

        key = f"{fill.venue.value}_{fill.symbol}"
        if fill.client_order_id in self._active_orders.get(key, []):
            self._active_orders[key].remove(fill.client_order_id)

    async def on_order_update(self, event: Event) -> None:
        from quant.core.data import Order, OrderStatus

        order = event.payload
        if not isinstance(order, Order):
            return

        key = f"{order.venue.value}_{order.symbol}"
        if order.status in (
            OrderStatus.FILLED,
            OrderStatus.CANCELLED,
            OrderStatus.REJECTED,
            OrderStatus.EXPIRED,
        ):
            if order.client_order_id in self._active_orders.get(key, []):
                self._active_orders[key].remove(order.client_order_id)

    def _track_order(self, symbol: str, venue: Venue, client_order_id: str) -> None:
        key = f"{venue.value}_{symbol}"
        if key not in self._active_orders:
            self._active_orders[key] = []
        self._active_orders[key].append(client_order_id)

        if len(self._active_orders[key]) > self.max_orders:
            oldest = self._active_orders[key].pop(0)
            self.engine.cancel_order(oldest)
