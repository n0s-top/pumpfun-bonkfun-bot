from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import uuid4


class Side(Enum):
    BUY = "buy"
    SELL = "sell"


class OrderType(Enum):
    MARKET = "market"
    LIMIT = "limit"
    STOP = "stop"
    STOP_LIMIT = "stop_limit"
    TWAP = "twap"
    VWAP = "vwap"
    ICEBERG = "iceberg"


class OrderStatus(Enum):
    PENDING = "pending"
    SUBMITTED = "submitted"
    PARTIAL = "partial"
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    EXPIRED = "expired"


class Venue(Enum):
    JUPITER = "jupiter"
    ORCA = "orca"
    RAYDIUM_CLMM = "raydium_clmm"
    RAYDIUM_CPMM = "raydium_cpmm"
    PHOENIX = "phoenix"
    DRIFT = "drift"
    OPENBOOK = "openbook"
    PUMPSWAP = "pumpswap"
    METEORA = "meteora"
    LIFINITY = "lifinity"


@dataclass
class PriceLevel:
    price: Decimal
    size: Decimal
    orders: int = 1


@dataclass
class OrderBook:
    symbol: str
    venue: Venue
    bids: list[PriceLevel] = field(default_factory=list)
    asks: list[PriceLevel] = field(default_factory=list)
    timestamp: float = 0.0
    sequence: int = 0

    @property
    def best_bid(self) -> PriceLevel | None:
        return self.bids[0] if self.bids else None

    @property
    def best_ask(self) -> PriceLevel | None:
        return self.asks[0] if self.asks else None

    @property
    def mid_price(self) -> Decimal | None:
        if self.best_bid and self.best_ask:
            return (self.best_bid.price + self.best_ask.price) / 2
        return None

    @property
    def spread(self) -> Decimal | None:
        if self.best_bid and self.best_ask:
            return self.best_ask.price - self.best_bid.price
        return None

    @property
    def spread_bps(self) -> Decimal | None:
        mid = self.mid_price
        if mid and mid > 0:
            return (self.spread / mid) * 10000
        return None


@dataclass
class Trade:
    symbol: str
    venue: Venue
    side: Side
    price: Decimal
    size: Decimal
    timestamp: float
    trade_id: str = field(default_factory=lambda: str(uuid4()))
    maker_order_id: str | None = None
    taker_order_id: str | None = None
    fee: Decimal = Decimal("0")
    fee_asset: str = ""


@dataclass
class FundingRate:
    symbol: str
    venue: Venue
    rate: Decimal
    timestamp: float
    next_funding_time: float | None = None
    predicted_rate: Decimal | None = None


@dataclass
class MarketSnapshot:
    symbol: str
    venue: Venue
    orderbook: OrderBook | None = None
    recent_trades: list[Trade] = field(default_factory=list)
    funding_rate: FundingRate | None = None
    timestamp: float = 0.0


@dataclass
class Order:
    symbol: str
    venue: Venue
    side: Side
    order_type: OrderType
    size: Decimal
    price: Decimal | None = None
    stop_price: Decimal | None = None
    client_order_id: str = field(default_factory=lambda: str(uuid4()))
    status: OrderStatus = OrderStatus.PENDING
    filled_size: Decimal = Decimal("0")
    avg_fill_price: Decimal = Decimal("0")
    remaining_size: Decimal = Decimal("0")
    timestamp: float = 0.0
    update_time: float = 0.0
    reduce_only: bool = False
    post_only: bool = False
    ioc: bool = False
    fok: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class Fill:
    order_id: str
    client_order_id: str
    symbol: str
    venue: Venue
    side: Side
    price: Decimal
    size: Decimal
    fee: Decimal = Decimal("0")
    fee_asset: str = ""
    timestamp: float = 0.0
    fill_id: str = field(default_factory=lambda: str(uuid4()))
    liquidity: str = "taker"


@dataclass
class Position:
    symbol: str
    venue: Venue
    side: Side
    size: Decimal
    entry_price: Decimal
    mark_price: Decimal
    unrealized_pnl: Decimal = Decimal("0")
    realized_pnl: Decimal = Decimal("0")
    funding_pnl: Decimal = Decimal("0")
    fee_pnl: Decimal = Decimal("0")
    timestamp: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)

    @property
    def notional(self) -> Decimal:
        return self.size * self.mark_price

    @property
    def pnl_pct(self) -> Decimal:
        if self.entry_price > 0:
            return (self.mark_price - self.entry_price) / self.entry_price * 100
        return Decimal("0")


@dataclass
class Balance:
    asset: str
    free: Decimal
    locked: Decimal
    total: Decimal = Decimal("0")

    def __post_init__(self):
        self.total = self.free + self.locked


@dataclass
class Account:
    venue: Venue
    balances: dict[str, Balance] = field(default_factory=dict)
    positions: dict[str, Position] = field(default_factory=dict)
    open_orders: dict[str, Order] = field(default_factory=dict)
    timestamp: float = 0.0


@dataclass
class Portfolio:
    accounts: dict[Venue, Account] = field(default_factory=dict)
    total_value_usd: Decimal = Decimal("0")
    total_pnl_usd: Decimal = Decimal("0")
    daily_pnl_usd: Decimal = Decimal("0")
    timestamp: float = 0.0

    def get_position(self, symbol: str, venue: Venue) -> Position | None:
        return self.accounts.get(venue, Account(venue=venue)).positions.get(symbol)

    def get_balance(self, asset: str, venue: Venue) -> Balance | None:
        return self.accounts.get(venue, Account(venue=venue)).balances.get(asset)
