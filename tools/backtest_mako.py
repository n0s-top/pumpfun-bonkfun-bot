"""Backtest pump.fun trades from mako JSONL exports.

Reads line-delimited trade records (rec_*.jsonl), enters once per mint on the
first buy seen, and exits on a partial take-profit ladder, a stop, or a
hold-time cap using subsequent trade prices. Every round trip is charged the
venue fee on both legs so the result is net, not the gross a chart-price fill
would show. Prints an aggregate summary and the same result with the single
best closed trade removed, since a strategy that only works with its best coin
has no edge. No funds move; it only replays recorded prices.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from solders.pubkey import Pubkey

# pump.fun charges ~1.25% per leg; a server bot adds ~1% per leg. Default to
# the protocol fee alone; raise --fee to model a bot's cut on top.
DEFAULT_FEE = 0.0125


def normalize_mint(value: object) -> str | None:
    """Return a canonical base58 mint, or None for malformed data."""
    if not isinstance(value, str):
        return None
    candidate = value.strip().rstrip(".,;")
    try:
        return str(Pubkey.from_string(candidate))
    except (TypeError, ValueError):
        return None


def iter_records(path: Path):
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


@dataclass
class Position:
    entry_price: float
    size_sol: float
    tokens: float
    exit_sl: float
    hold_index: int
    tp1: float = 0.0
    tp2: float = 0.0
    last_price: float = 0.0
    realized: float = 0.0
    remaining: float = 0.0
    closed: bool = False
    won: bool = False
    entry_timestamp: datetime | None = None
    tp1_sold: bool = False
    entry_tip: float = 0.0
    exit_tip_total: float = 0.0


@dataclass
class Result:
    wins: int = 0
    losses: int = 0
    opens: int = 0
    realized_sol: float = 0.0
    unrealized_sol: float = 0.0
    trade_pnls: list[float] = field(default_factory=list)


def _close(
    pos: Position,
    price: float,
    fee: float,
    slippage: float,
    tip_sol: float,
    impact: float,
) -> float:
    """Sell the remaining tokens at `price`, charge fee/slippage/tip/impact.

    Slippage and impact fill the sell below the recorded price; the tip is a
    flat SOL cost per leg (priority fee + Jito), charged on both legs.
    """
    if pos.remaining <= 0:
        return 0.0
    fill = price * (1 - slippage - impact)
    proceeds = pos.remaining * fill * (1 - fee)
    spent = pos.size_sol * (1 + fee) + pos.entry_tip
    pnl = pos.realized + proceeds - spent - pos.exit_tip_total - tip_sol
    pos.realized += proceeds
    pos.remaining = 0.0
    pos.closed = True
    pos.won = pnl > 0
    return pnl


def _record_close(
    res: Result,
    pos: Position,
    price: float,
    fee: float,
    mint: str,
    closed: set[str],
    positions: dict[str, Position],
    slippage: float,
    tip_sol: float,
    impact: float,
) -> None:
    """Close `pos` at `price`, book its PnL, and drop it from the open set."""
    pnl = _close(pos, price, fee, slippage, tip_sol, impact)
    res.realized_sol += pnl
    res.trade_pnls.append(pnl)
    if pos.won:
        res.wins += 1
    else:
        res.losses += 1
    closed.add(mint)
    del positions[mint]


def _partial_sell(
    pos: Position,
    price: float,
    fee: float,
    slippage: float,
    tip_sol: float,
    impact: float,
) -> None:
    """Sell half of a position at the first target and retain the rest."""
    if pos.tp1_sold or pos.remaining <= 0:
        return
    sold = pos.remaining * 0.5
    fill = price * (1 - slippage - impact)
    proceeds = sold * fill * (1 - fee)
    pos.realized += proceeds
    pos.remaining -= sold
    pos.tp1_sold = True
    pos.exit_tip_total += tip_sol


def load_wallets(path: Path) -> set[str]:
    """Read a wallet list: one base58 address per line, '#' comments ignored."""
    wallets: set[str] = set()
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            wallets.add(line)
    return wallets


def backtest(
    path: Path,
    tp: float,
    sl: float,
    size_sol: float,
    max_lines: int | None = None,
    fee: float = DEFAULT_FEE,
    hold_seconds: float | None = None,
    partial: bool = False,
    latency_trades: int = 0,
    slippage: float = 0.0,
    tip_sol: float = 0.0,
    impact_per_sol: float = 0.0,
    wallets: set[str] | None = None,
) -> Result:
    positions: dict[str, Position] = {}
    closed: set[str] = set()
    res = Result()
    lines = 0
    index = 0

    for rec in iter_records(path):
        lines += 1
        if max_lines is not None and lines > max_lines:
            break
        if rec.get("type") != "token_trade":
            continue
        ev = rec.get("event", {})
        mint = normalize_mint(ev.get("mint"))
        price = ev.get("price")
        tx_type = ev.get("txType")
        if not mint or price in (None, 0) or not tx_type:
            continue
        index += 1
        # Latency: the bot sees the chain `latency_trades` trades late, so the
        # first N records are unusable for entry.
        if index <= latency_trades:
            continue

        if mint in closed:
            continue
        if mint in positions:
            pos = positions[mint]
            pos.last_price = price
            impact = impact_per_sol * size_sol
            if hold_seconds is not None and pos.hold_index is not None:
                if pos.entry_timestamp is not None:
                    try:
                        stamp = ev.get("timestamp")
                        current = datetime.fromisoformat(
                            str(stamp).replace("Z", "+00:00")
                        )
                        elapsed = (current - pos.entry_timestamp).total_seconds()
                    except (TypeError, ValueError):
                        elapsed = (index - pos.hold_index) * _AVG_SECONDS
                else:
                    elapsed = (index - pos.hold_index) * _AVG_SECONDS
                if elapsed >= hold_seconds:
                    _record_close(
                        res,
                        pos,
                        price,
                        fee,
                        mint,
                        closed,
                        positions,
                        slippage,
                        tip_sol,
                        impact,
                    )
                    continue
            if partial:
                if pos.tp2 and price >= pos.tp2:
                    _record_close(
                        res,
                        pos,
                        price,
                        fee,
                        mint,
                        closed,
                        positions,
                        slippage,
                        tip_sol,
                        impact,
                    )
                    continue
                if pos.tp1 and price >= pos.tp1:
                    _partial_sell(pos, price, fee, slippage, tip_sol, impact)
                    continue
            elif pos.tp1 and price >= pos.tp1:
                _record_close(
                    res,
                    pos,
                    price,
                    fee,
                    mint,
                    closed,
                    positions,
                    slippage,
                    tip_sol,
                    impact,
                )
                continue
            if price <= pos.exit_sl:
                _record_close(
                    res,
                    pos,
                    price,
                    fee,
                    mint,
                    closed,
                    positions,
                    slippage,
                    tip_sol,
                    impact,
                )
                continue
            continue

        if tx_type != "buy":
            continue
        # SMW: only copy a buy made by a listed smart-money wallet.
        if wallets is not None and ev.get("user") not in wallets:
            continue
        impact = impact_per_sol * size_sol
        fill = price * (1 + slippage + impact)
        tokens = size_sol / fill
        try:
            entry_timestamp = datetime.fromisoformat(
                str(ev.get("timestamp", "")).replace("Z", "+00:00")
            )
        except (TypeError, ValueError):
            entry_timestamp = None
        positions[mint] = Position(
            entry_price=fill,
            size_sol=size_sol,
            tokens=tokens,
            exit_sl=fill * (1 - sl),
            hold_index=index,
            tp1=fill * (1 + tp),
            tp2=fill * (1 + 2 * tp) if partial else 0.0,
            last_price=price,
            remaining=tokens,
            entry_timestamp=entry_timestamp,
            entry_tip=tip_sol,
        )

    for pos in positions.values():
        impact = impact_per_sol * pos.size_sol
        res.unrealized_sol += (
            pos.remaining * pos.last_price * (1 - slippage - impact) * (1 - fee)
            - pos.size_sol * (1 + fee)
            - pos.entry_tip
            - pos.exit_tip_total
        )
        res.opens += 1

    return res


# Records carry no timestamp spacing we can trust for wall-clock holds, so a
# hold-time cap counts trades seen and converts with this average gap.
_AVG_SECONDS = 3.0


def _print_result(label: str, res: Result) -> None:
    total = res.wins + res.losses
    win_rate = (res.wins / total * 100) if total else 0.0
    print(f"[{label}]")
    print(f"  positions_entered={res.wins + res.losses + res.opens}")
    print(f"  wins={res.wins} losses={res.losses} open={res.opens}")
    print(f"  win_rate={win_rate:.2f}%")
    print(f"  realized_sol={res.realized_sol:.6f}")
    print(f"  unrealized_sol={res.unrealized_sol:.6f}")
    print(f"  net_sol={res.realized_sol + res.unrealized_sol:.6f}")


def _without_best(res: Result) -> Result:
    """Copy of `res` with its single best closed trade's PnL removed."""
    if not res.trade_pnls:
        return res
    pnls = list(res.trade_pnls)
    best = max(pnls)
    pnls.remove(best)
    wins = res.wins - (1 if best > 0 else 0)
    losses = res.losses - (1 if best <= 0 else 0)
    return Result(
        wins=wins,
        losses=losses,
        opens=res.opens,
        realized_sol=res.realized_sol - best,
        unrealized_sol=res.unrealized_sol,
        trade_pnls=pnls,
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="Backtest mako pump.fun trade JSONL")
    ap.add_argument("path", help="Path to rec_*.jsonl")
    ap.add_argument(
        "--tp", type=float, default=0.30, help="Take profit fraction (default 0.30)"
    )
    ap.add_argument(
        "--sl", type=float, default=0.30, help="Stop loss fraction (default 0.30)"
    )
    ap.add_argument(
        "--size", type=float, default=0.0001, help="SOL per entry (default 0.0001)"
    )
    ap.add_argument(
        "--fee",
        type=float,
        default=DEFAULT_FEE,
        help=f"Per-leg venue fee fraction (default {DEFAULT_FEE})",
    )
    ap.add_argument(
        "--hold-seconds",
        type=float,
        default=None,
        help="Exit after this many seconds (converted from trades seen)",
    )
    ap.add_argument(
        "--partial",
        action="store_true",
        help="Scale out half at +tp, rest at +2*tp (TP ladder)",
    )
    ap.add_argument(
        "--max-lines",
        type=int,
        default=None,
        help="Max lines to read (for quick smoke test)",
    )
    ap.add_argument(
        "--latency-trades",
        type=int,
        default=0,
        help="Ignore the first N trades as entry signals (models chain latency)",
    )
    ap.add_argument(
        "--slippage",
        type=float,
        default=0.0,
        help="Adverse fill fraction per leg (e.g. 0.02 = 2%%)",
    )
    ap.add_argument(
        "--tip",
        type=float,
        default=0.0,
        help="Flat SOL tip+priority per leg (charged on entry and exit)",
    )
    ap.add_argument(
        "--impact",
        type=float,
        default=0.0,
        help="Price impact fraction per SOL of size (e.g. 0.5 = 50%% per SOL)",
    )
    ap.add_argument(
        "--wallets-file",
        type=str,
        default=None,
        help="Only copy buys from wallets listed in this file (SMW strategy)",
    )
    args = ap.parse_args()
    wallets = load_wallets(Path(args.wallets_file)) if args.wallets_file else None
    res = backtest(
        Path(args.path),
        args.tp,
        args.sl,
        args.size,
        args.max_lines,
        args.fee,
        args.hold_seconds,
        args.partial,
        args.latency_trades,
        args.slippage,
        args.tip,
        args.impact,
        wallets,
    )
    _print_result("all", res)
    _print_result("without best trade", _without_best(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
