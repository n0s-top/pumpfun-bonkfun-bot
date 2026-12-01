from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from quant.core.data import (
    Account,
    Balance,
    Fill,
    Order,
    OrderStatus,
    Portfolio,
    Position,
    Side,
    Venue,
)
from quant.core.engine import Component
from quant.core.events import Event, EventType


@dataclass
class PositionSummary:
    symbol: str
    venue: Venue
    side: Side
    size: Decimal
    entry_price: Decimal
    mark_price: Decimal
    unrealized_pnl: Decimal
    realized_pnl: Decimal
    funding_pnl: Decimal
    fee_pnl: Decimal
    total_pnl: Decimal
    notional: Decimal
    pnl_pct: Decimal
    timestamp: float


@dataclass
class PortfolioSummary:
    total_value: Decimal
    total_cash: Decimal
    total_positions_value: Decimal
    total_unrealized_pnl: Decimal
    total_realized_pnl: Decimal
    total_funding_pnl: Decimal
    total_fee_pnl: Decimal
    total_pnl: Decimal
    daily_pnl: Decimal
    positions: list[PositionSummary]
    venue_allocation: dict[Venue, Decimal]
    symbol_allocation: dict[str, Decimal]
    timestamp: float


class PortfolioManager(Component):
    def __init__(self, config: Any, engine: Any, event_bus: Any = None):
        super().__init__("portfolio_manager", event_bus)
        self.config = config
        self.engine = engine
        self.portfolio = Portfolio()
        self._daily_start_value = Decimal("0")
        self._position_history: list[PositionSummary] = []
        self._pnl_history: list[tuple[float, Decimal]] = []

    async def start(self) -> None:
        self._daily_start_value = self._calculate_total_value()
        self.event_bus.subscribe(EventType.FILL, self._on_fill)
        self.event_bus.subscribe(EventType.ORDER_UPDATE, self._on_order_update)
        self.event_bus.subscribe(EventType.MARKET_DATA, self._on_market_data)

    async def stop(self) -> None:
        pass

    def _calculate_total_value(self) -> Decimal:
        total = Decimal("0")
        for account in self.portfolio.accounts.values():
            for balance in account.balances.values():
                total += balance.total
            for position in account.positions.values():
                total += position.notional
        return total

    def _on_fill(self, event: Event) -> None:
        fill = event.payload
        self._update_position_from_fill(fill)
        self._publish_portfolio_update()

    def _on_order_update(self, event: Event) -> None:
        order = event.payload
        self._update_open_orders(order)

    def _on_market_data(self, event: Event) -> None:
        from quant.core.data import MarketSnapshot

        snapshot = event.payload
        if (
            isinstance(snapshot, MarketSnapshot)
            and snapshot.orderbook
            and snapshot.orderbook.mid_price
        ):
            self._update_mark_price(
                snapshot.symbol, snapshot.venue, snapshot.orderbook.mid_price
            )

    def _update_position_from_fill(self, fill: Fill) -> None:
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

        position.unrealized_pnl = (
            (position.mark_price - position.entry_price) * position.size
            if position.side == Side.BUY
            else (position.entry_price - position.mark_price) * position.size
        )

        position.fee_pnl -= fill.fee

        if position.size == 0:
            account.positions.pop(pos_key, None)

    def _update_open_orders(self, order: Order) -> None:
        account = self.portfolio.accounts.setdefault(
            order.venue, Account(venue=order.venue)
        )
        if order.status in (
            OrderStatus.FILLED,
            OrderStatus.CANCELLED,
            OrderStatus.REJECTED,
            OrderStatus.EXPIRED,
        ):
            account.open_orders.pop(order.client_order_id, None)
        else:
            account.open_orders[order.client_order_id] = order

    def _update_mark_price(self, symbol: str, venue: Venue, price: Decimal) -> None:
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

    def update_balances(self, venue: Venue, balances: dict[str, Balance]) -> None:
        account = self.portfolio.accounts.setdefault(venue, Account(venue=venue))
        account.balances = balances

    def _publish_portfolio_update(self) -> None:
        self._update_portfolio_metrics()
        self.event_bus.publish(
            Event(
                type=EventType.PORTFOLIO_UPDATE,
                payload=self.portfolio,
                source="portfolio_manager",
            )
        )

    def _update_portfolio_metrics(self) -> None:
        total_value = self._calculate_total_value()
        self.portfolio.total_value_usd = total_value

        if self._daily_start_value > 0:
            self.portfolio.daily_pnl_usd = total_value - self._daily_start_value

        total_pnl = Decimal("0")
        for account in self.portfolio.accounts.values():
            for position in account.positions.values():
                total_pnl += (
                    position.unrealized_pnl
                    + position.realized_pnl
                    + position.funding_pnl
                    + position.fee_pnl
                )

        self.portfolio.total_pnl_usd = total_pnl

        self._pnl_history.append((__import__("time").time(), total_value))

    def get_summary(self) -> PortfolioSummary:
        positions = []
        venue_allocation = defaultdict(Decimal)
        symbol_allocation = defaultdict(Decimal)
        total_cash = Decimal("0")
        total_positions_value = Decimal("0")
        total_unrealized = Decimal("0")
        total_realized = Decimal("0")
        total_funding = Decimal("0")
        total_fee = Decimal("0")

        for venue, account in self.portfolio.accounts.items():
            for balance in account.balances.values():
                total_cash += balance.total

            for position in account.positions.values():
                pos_summary = PositionSummary(
                    symbol=position.symbol,
                    venue=position.venue,
                    side=position.side,
                    size=position.size,
                    entry_price=position.entry_price,
                    mark_price=position.mark_price,
                    unrealized_pnl=position.unrealized_pnl,
                    realized_pnl=position.realized_pnl,
                    funding_pnl=position.funding_pnl,
                    fee_pnl=position.fee_pnl,
                    total_pnl=position.unrealized_pnl
                    + position.realized_pnl
                    + position.funding_pnl
                    + position.fee_pnl,
                    notional=position.notional,
                    pnl_pct=position.pnl_pct,
                    timestamp=position.timestamp,
                )
                positions.append(pos_summary)
                total_positions_value += position.notional
                total_unrealized += position.unrealized_pnl
                total_realized += position.realized_pnl
                total_funding += position.funding_pnl
                total_fee += position.fee_pnl
                venue_allocation[venue] += position.notional
                symbol_allocation[position.symbol] += position.notional

        total_value = total_cash + total_positions_value
        total_pnl = total_unrealized + total_realized + total_funding + total_fee

        return PortfolioSummary(
            total_value=total_value,
            total_cash=total_cash,
            total_positions_value=total_positions_value,
            total_unrealized_pnl=total_unrealized,
            total_realized_pnl=total_realized,
            total_funding_pnl=total_funding,
            total_fee_pnl=total_fee,
            total_pnl=total_pnl,
            daily_pnl=self.portfolio.daily_pnl_usd,
            positions=positions,
            venue_allocation=dict(venue_allocation),
            symbol_allocation=dict(symbol_allocation),
            timestamp=__import__("time").time(),
        )

    def get_position(self, symbol: str, venue: Venue) -> Position | None:
        account = self.portfolio.accounts.get(venue)
        return account.positions.get(symbol) if account else None

    def get_all_positions(self) -> list[Position]:
        positions = []
        for account in self.portfolio.accounts.values():
            positions.extend(account.positions.values())
        return positions

    def get_venue_positions(self, venue: Venue) -> list[Position]:
        account = self.portfolio.accounts.get(venue)
        return list(account.positions.values()) if account else []

    def reset_daily_pnl(self) -> None:
        self._daily_start_value = self._calculate_total_value()
