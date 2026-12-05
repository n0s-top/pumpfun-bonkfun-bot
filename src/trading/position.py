"""Position management for take-profit / stop-loss exits."""

from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum

from solders.pubkey import Pubkey

from trading.indicators import rsi
from trading.pnl import CostBasis, Realised, format_price

#: How many recent prices are kept for the optional RSI exit.
_RSI_HISTORY_MAXLEN = 120


class ExitReason(Enum):
    """Reasons for position exit."""

    TAKE_PROFIT = "take_profit"
    STOP_LOSS = "stop_loss"
    MAX_HOLD_TIME = "max_hold_time"
    TRAILING_STOP = "trailing_stop"
    BREAKEVEN = "breakeven"
    TIME_STOP = "time_stop"
    SOURCE_SELL = "source_sell"
    MANUAL = "manual"
    RSI = "rsi"
    FLOW_EXIT = "flow_exit"


@dataclass
class Position:
    """Represents an active trading position."""

    # Token information
    mint: Pubkey
    symbol: str

    # Position details
    entry_price: float
    quantity: float
    entry_time: datetime
    #: `quantity` in raw token units, exact; the sell uses it when known.
    quantity_raw: int | None = None
    #: Wallet address that was copied for this position
    source_wallet: str = ""

    # Exit conditions
    take_profit_price: float | None = None
    stop_loss_price: float | None = None
    max_hold_time: int | None = None  # seconds
    trailing_stop_percentage: float | None = None  # 0.2 = 20% from peak
    breakeven_after_percentage: float | None = None  # move SL to 0 after +X%
    time_stop_seconds: int | None = None  # separate from max_hold_time
    peak_price: float | None = None  # high-water mark for trailing stop
    # Optional RSI exit; None disables it. `price_history` is filled by
    # `record_price` and only read when `rsi_period` is set.
    rsi_period: int | None = None
    rsi_exit_below: float | None = None
    rsi_exit_above: float | None = None
    price_history: deque = field(
        default_factory=lambda: deque(maxlen=_RSI_HISTORY_MAXLEN),
        repr=False,
        compare=False,
    )

    # Status
    is_active: bool = True
    exit_reason: ExitReason | None = None
    exit_price: float | None = None
    exit_time: datetime | None = None

    #: What each token cost, for the realised PnL; None: priced at entry_price.
    cost: CostBasis | None = None
    #: The PnL of the sales so far.
    realised: Realised = field(default_factory=Realised)

    @classmethod
    def create_from_buy_result(  # noqa: PLR0913, PLR0917
        cls,
        mint: Pubkey,
        symbol: str,
        entry_price: float,
        quantity: float,
        take_profit_percentage: float | None = None,
        stop_loss_percentage: float | None = None,
        max_hold_time: int | None = None,
        quantity_raw: int | None = None,
        trailing_stop_percentage: float | None = None,
        breakeven_after_percentage: float | None = None,
        time_stop_seconds: int | None = None,
        source_wallet: str = "",
        rsi_period: int | None = None,
        rsi_exit_below: float | None = None,
        rsi_exit_above: float | None = None,
    ) -> "Position":
        """Create a position from a successful buy transaction.

        Args:
            mint: Token mint address
            symbol: Token symbol
            entry_price: Price at which position was entered
            quantity: Quantity of tokens purchased
            take_profit_percentage: Take profit percentage (0.5 = 50% profit)
            stop_loss_percentage: Stop loss percentage (0.2 = 20% loss)
            max_hold_time: Maximum hold time in seconds
            quantity_raw: `quantity` in raw token units, when the buy read it exactly
            trailing_stop_percentage: Trail stop from peak price (0.2 = 20%)
            breakeven_after_percentage: Move stop-loss to entry after +X% gain
            time_stop_seconds: Exit after this many seconds (separate from max_hold)

        Returns:
            Position instance
        """
        take_profit_price = None
        if take_profit_percentage is not None:
            take_profit_price = entry_price * (1 + take_profit_percentage)

        stop_loss_price = None
        if stop_loss_percentage is not None:
            stop_loss_price = entry_price * (1 - stop_loss_percentage)

        return cls(
            mint=mint,
            symbol=symbol,
            entry_price=entry_price,
            quantity=quantity,
            quantity_raw=quantity_raw,
            entry_time=datetime.utcnow(),
            take_profit_price=take_profit_price,
            stop_loss_price=stop_loss_price,
            max_hold_time=max_hold_time,
            trailing_stop_percentage=trailing_stop_percentage,
            breakeven_after_percentage=breakeven_after_percentage,
            time_stop_seconds=time_stop_seconds,
            peak_price=entry_price,
            source_wallet=source_wallet,
            rsi_period=rsi_period,
            rsi_exit_below=rsi_exit_below,
            rsi_exit_above=rsi_exit_above,
        )

    def record_price(self, current_price: float) -> None:
        """Keep a recent price for the optional RSI exit; non-positive is ignored."""
        if current_price > 0:
            self.price_history.append(current_price)

    def should_exit(  # noqa: C901, PLR0911
        self, current_price: float
    ) -> tuple[bool, ExitReason | None]:
        """Check if position should be exited based on current conditions.

        Args:
            current_price: Current token price

        Returns:
            Tuple of (should_exit, exit_reason)
        """
        if not self.is_active:
            return False, None

        # Update trailing-stop high-water mark.
        if current_price > 0:
            if self.peak_price is None or current_price > self.peak_price:
                self.peak_price = current_price

        # Breakeven: move stop-loss to entry after enough gain.
        if (
            self.breakeven_after_percentage is not None
            and current_price
            >= self.entry_price * (1 + self.breakeven_after_percentage)
            and (
                self.stop_loss_price is None or self.stop_loss_price < self.entry_price
            )
        ):
            self.stop_loss_price = self.entry_price

        if self.take_profit_price and current_price >= self.take_profit_price:
            return True, ExitReason.TAKE_PROFIT

        if self.stop_loss_price and current_price <= self.stop_loss_price:
            return (
                True,
                ExitReason.BREAKEVEN
                if self.stop_loss_price == self.entry_price
                else ExitReason.STOP_LOSS,
            )

        if (
            self.trailing_stop_percentage is not None
            and self.peak_price is not None
            and current_price <= self.peak_price * (1 - self.trailing_stop_percentage)
        ):
            return True, ExitReason.TRAILING_STOP

        if self._rsi_exit():
            return True, ExitReason.RSI

        if self.should_exit_on_time():
            return True, ExitReason.MAX_HOLD_TIME

        if self.should_exit_on_time_stop():
            return True, ExitReason.TIME_STOP

        return False, None

    def _rsi_exit(self) -> bool:
        """Whether the optional RSI exit fires; False unless configured and crossed."""
        if not self.rsi_period or (
            self.rsi_exit_below is None and self.rsi_exit_above is None
        ):
            return False
        value = rsi(list(self.price_history), self.rsi_period)
        if value is None:
            return False
        return (self.rsi_exit_below is not None and value <= self.rsi_exit_below) or (
            self.rsi_exit_above is not None and value >= self.rsi_exit_above
        )

    def should_exit_on_time(self) -> bool:
        """Check the one exit condition that needs no price.

        `should_exit` cannot answer anything without a current price, so a
        caller whose price read just failed has no way to ask about
        `max_hold_time` — which does not depend on a price at all. Split out so
        a dead price feed cannot hold a position open past its deadline.

        Returns:
            Whether an active position has been held for at least max_hold_time
        """
        if not self.is_active or not self.max_hold_time:
            return False
        elapsed_time = (datetime.utcnow() - self.entry_time).total_seconds()
        return elapsed_time >= self.max_hold_time

    def should_exit_on_time_stop(self) -> bool:
        """Check the time-stop exit, separate from max_hold_time."""
        if not self.is_active or not self.time_stop_seconds:
            return False
        elapsed_time = (datetime.utcnow() - self.entry_time).total_seconds()
        return elapsed_time >= self.time_stop_seconds

    def close_position(self, exit_price: float, exit_reason: ExitReason) -> None:
        """Close the position with exit details.

        Args:
            exit_price: Price at which position was exited
        """
        self.is_active = False
        self.exit_price = exit_price
        self.exit_reason = exit_reason
        self.exit_time = datetime.utcnow()

    def get_pnl(
        self, current_price: float | None = None, quantity: float | None = None
    ) -> dict:
        """Calculate profit/loss for the position.

        Args:
            current_price: Current price (uses exit_price if position is closed)
            quantity: Whole tokens to count, such as the part a sell sold;
                None counts the whole position

        Returns:
            Dictionary with PnL information
        """
        if self.is_active and current_price is None:
            raise ValueError("current_price required for active position")

        price_to_use = self.exit_price if not self.is_active else current_price
        if price_to_use is None:
            raise ValueError("No price available for PnL calculation")

        price_change = price_to_use - self.entry_price
        price_change_pct = (price_change / self.entry_price) * 100
        if quantity is None:
            quantity = self.quantity
        unrealized_pnl = price_change * quantity

        return {
            "entry_price": self.entry_price,
            "current_price": price_to_use,
            "price_change": price_change,
            "price_change_pct": price_change_pct,
            "unrealized_pnl_quote": unrealized_pnl,
            "quantity": quantity,
        }

    def __str__(self) -> str:
        """String representation of position."""
        if self.is_active:
            status = "ACTIVE"
        elif self.exit_reason:
            status = f"CLOSED ({self.exit_reason.value})"
        else:
            status = "CLOSED (UNKNOWN)"
        return (
            f"Position({self.symbol}: {self.quantity:.6f} @ "
            f"{format_price(self.entry_price)} - {status})"
        )
