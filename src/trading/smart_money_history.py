"""Discover recent wallets whose simulated copy trades remain profitable."""

from __future__ import annotations

import json
import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from solders.pubkey import Pubkey

SOL_QUOTE_MINT = str(Pubkey.default())
HISTORY_MAX_AGE_SECONDS = 7 * 24 * 60 * 60
HISTORY_MIN_TRADES = 12
HISTORY_MIN_OOS_TRADES = 5
HISTORY_BUNDLE_MIN_WALLETS = 3
WALK_FORWARD_MIN_TRAIN_FRACTION = 0.5
MIN_WALLET_SAMPLE = 2


@dataclass(frozen=True)
class HistoricalTrade:
    mint: str
    wallet: str
    price: float
    is_buy: bool
    timestamp: float
    index: int
    slot: int | None


@dataclass(frozen=True)
class WalletPerformance:
    wallet: str
    trades: int
    net_sol: float
    net_without_best_sol: float


@dataclass(frozen=True)
class WalkForwardWallet:
    """A wallet's training score and later holdout results."""

    wallet: str
    train_trades: int
    train_score: float
    train_win_rate: float
    train_net_without_best_sol: float
    test_trades: int
    test_net_sol: float
    test_net_without_best_sol: float
    required_test_trades: int = HISTORY_MIN_OOS_TRADES

    @property
    def eligible(self) -> bool:
        return (
            self.train_net_without_best_sol > 0
            and self.test_trades >= self.required_test_trades
            and self.test_net_without_best_sol > 0
        )


@dataclass(frozen=True)
class HistoryDiscovery:
    candidates: list[WalletPerformance]
    accepted_events: int
    rejected_rows: int
    skipped_bundle_buys: int
    skipped_late_entries: int


@dataclass(frozen=True)
class CopyModel:
    size_sol: float
    fee: float
    tip_sol: float
    buy_slippage: float
    sell_slippage: float
    impact_per_sol: float
    take_profit: float
    stop_loss: float
    hold_seconds: float
    network_fee_sol: float = 0.000005
    buy_priority_fee_sol: float = 0.0
    sell_priority_fee_sol: float = 0.0

    def __post_init__(self) -> None:
        values = (
            self.size_sol,
            self.fee,
            self.tip_sol,
            self.buy_slippage,
            self.sell_slippage,
            self.impact_per_sol,
            self.take_profit,
            self.stop_loss,
            self.hold_seconds,
            self.network_fee_sol,
            self.buy_priority_fee_sol,
            self.sell_priority_fee_sol,
        )
        if (
            not all(math.isfinite(value) for value in values)
            or self.size_sol <= 0
            or self.fee < 0
            or self.tip_sol < 0
            or self.network_fee_sol < 0
            or self.buy_priority_fee_sol < 0
            or self.sell_priority_fee_sol < 0
            or self.buy_slippage < 0
            or self.sell_slippage < 0
            or self.impact_per_sol < 0
            or self.sell_slippage + self.impact_per_sol * self.size_sol >= 1
            or self.take_profit < 0
            or not 0 < self.stop_loss <= 1
            or self.hold_seconds <= 0
        ):
            raise ValueError("invalid smart-money copy model")


def copy_entry_fill(price: float, model: CopyModel) -> float:
    impact = model.impact_per_sol * model.size_sol
    return price * (1 + model.buy_slippage + impact)


def copy_exit_thresholds(entry_fill: float, model: CopyModel) -> tuple[float, float]:
    return (
        entry_fill * (1 + model.take_profit),
        entry_fill * (1 - model.stop_loss),
    )


def copy_trade_pnl(entry_fill: float, exit_price: float, model: CopyModel) -> float:
    impact = model.impact_per_sol * model.size_sol
    tokens = model.size_sol / entry_fill
    spent = (
        model.size_sol * (1 + model.fee)
        + model.tip_sol
        + model.network_fee_sol
        + model.buy_priority_fee_sol
    )
    proceeds = (
        tokens * exit_price * (1 - model.sell_slippage - impact) * (1 - model.fee)
        - model.tip_sol
        - model.network_fee_sol
        - model.sell_priority_fee_sol
    )
    return proceeds - spent


def _parse_timestamp(value: object) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    timestamp = parsed.timestamp()
    return timestamp if math.isfinite(timestamp) else None


def _load_trades(
    path: Path, *, as_of: float, max_age_seconds: float
) -> tuple[list[HistoricalTrade], int]:
    trades: list[HistoricalTrade] = []
    rows = 0
    with path.open("r", encoding="utf-8") as file:
        for index, line in enumerate(file, start=1):
            if not line.strip():
                continue
            rows += 1
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            trade = _parse_trade_record(
                record, index, as_of=as_of, max_age_seconds=max_age_seconds
            )
            if trade is None:
                continue
            trades.append(trade)
    trades.sort(key=lambda trade: (trade.timestamp, trade.index))
    return trades, rows


def _parse_trade_record(
    record: object, index: int, *, as_of: float, max_age_seconds: float
) -> HistoricalTrade | None:
    if not isinstance(record, dict) or record.get("type") != "token_trade":
        return None
    event = record.get("event")
    if not isinstance(event, dict) or str(event.get("quote_mint")) != SOL_QUOTE_MINT:
        return None
    mint = event.get("mint")
    wallet = event.get("user")
    side = event.get("txType")
    timestamp = _parse_timestamp(event.get("timestamp"))
    try:
        price = float(event.get("price"))
    except (TypeError, ValueError):
        return None
    if (
        not isinstance(mint, str)
        or not isinstance(wallet, str)
        or not wallet
        or side not in ("buy", "sell")
        or price <= 0
        or not math.isfinite(price)
        or timestamp is None
        or timestamp > as_of
        or as_of - timestamp > max_age_seconds
    ):
        return None
    try:
        mint = str(Pubkey.from_string(mint))
    except (TypeError, ValueError):
        return None
    slot_value = event.get("slot")
    slot = (
        slot_value
        if isinstance(slot_value, int) and not isinstance(slot_value, bool)
        else None
    )
    return HistoricalTrade(
        mint=mint,
        wallet=wallet,
        price=price,
        is_buy=side == "buy",
        timestamp=timestamp,
        index=index,
        slot=slot,
    )


def _copy_pnl(
    events: list[HistoricalTrade],
    entry_index: int,
    model: CopyModel,
) -> float | None:
    entry = events[entry_index]
    fill = copy_entry_fill(entry.price, model)
    if fill <= 0:
        return None

    tp_price, sl_price = copy_exit_thresholds(fill, model)
    exit_price: float | None = None
    for event in events[entry_index + 1 :]:
        age_reached = event.timestamp - entry.timestamp >= model.hold_seconds
        tp_hit = event.price >= tp_price
        sl_hit = event.price <= sl_price
        if tp_hit or sl_hit or age_reached:
            exit_price = event.price
            break
    if exit_price is None:
        later_prices = events[entry_index + 1 :]
        if not later_prices:
            return None
        exit_price = later_prices[-1].price

    return copy_trade_pnl(fill, exit_price, model)


def discover_profitable_wallets(
    path: str | Path,
    *,
    model: CopyModel,
    top: int = 20,
    min_trades: int = HISTORY_MIN_TRADES,
    max_age_seconds: float = HISTORY_MAX_AGE_SECONDS,
    max_entry_runup_pct: float | None = None,
    as_of: float | None = None,
) -> HistoryDiscovery:
    """Rank first buyers by recent, cost-adjusted copy PnL.

    Candidates need ``min_trades`` closed simulations and positive net PnL
    after removing their best single trade.
    """
    if (
        top < 1
        or min_trades < 1
        or not math.isfinite(max_age_seconds)
        or (
            max_entry_runup_pct is not None
            and (
                isinstance(max_entry_runup_pct, bool)
                or not math.isfinite(max_entry_runup_pct)
                or max_entry_runup_pct < 0
            )
        )
    ):
        raise ValueError("invalid smart-money history limits")
    reference_time = as_of if as_of is not None else datetime.now().timestamp()
    if not math.isfinite(reference_time) or max_age_seconds <= 0:
        raise ValueError("invalid smart-money history time range")
    trades, rows = _load_trades(
        Path(path), as_of=reference_time, max_age_seconds=max_age_seconds
    )
    by_mint: dict[str, list[HistoricalTrade]] = defaultdict(list)
    for trade in trades:
        by_mint[trade.mint].append(trade)

    wallet_pnls, skipped_bundle_buys, skipped_late_entries = _build_wallet_pnls(
        by_mint, model, max_entry_runup_pct
    )

    candidates: list[WalletPerformance] = []
    for wallet, pnls in wallet_pnls.items():
        if len(pnls) < min_trades:
            continue
        net = sum(pnls)
        net_without_best = net - max(pnls)
        if net_without_best <= 0:
            continue
        candidates.append(
            WalletPerformance(
                wallet=wallet,
                trades=len(pnls),
                net_sol=net,
                net_without_best_sol=net_without_best,
            )
        )
    candidates.sort(
        key=lambda item: (
            item.net_without_best_sol,
            item.net_without_best_sol / item.trades,
            item.trades,
        ),
        reverse=True,
    )
    return HistoryDiscovery(
        candidates=candidates[:top],
        accepted_events=len(trades),
        rejected_rows=rows - len(trades),
        skipped_bundle_buys=skipped_bundle_buys,
        skipped_late_entries=skipped_late_entries,
    )


def _build_wallet_pnls(
    by_mint: dict[str, list[HistoricalTrade]],
    model: CopyModel,
    max_entry_runup_pct: float | None = None,
) -> tuple[dict[str, list[float]], int, int]:
    """Simulate copy PnL for every wallet's first buy of each mint.

    Returns (wallet_pnls, skipped_bundle_buys, skipped_late_entries).
    """
    outcomes, skipped_bundle_buys, skipped_late_entries = _build_wallet_outcomes(
        by_mint, model, max_entry_runup_pct
    )
    return (
        {
            wallet: [pnl for _timestamp, pnl in rows]
            for wallet, rows in outcomes.items()
        },
        skipped_bundle_buys,
        skipped_late_entries,
    )


def _build_wallet_outcomes(
    by_mint: dict[str, list[HistoricalTrade]],
    model: CopyModel,
    max_entry_runup_pct: float | None = None,
) -> tuple[dict[str, list[tuple[float, float]]], int, int]:
    """Return each simulated copy PnL with its entry timestamp."""
    wallet_outcomes: dict[str, list[tuple[float, float]]] = defaultdict(list)
    skipped_bundle_buys = 0
    skipped_late_entries = 0
    for events in by_mint.values():
        slot_buyers: dict[int, set[str]] = defaultdict(set)
        for event in events:
            if event.is_buy and event.slot is not None:
                slot_buyers[event.slot].add(event.wallet)
        bundled_slots = {
            slot
            for slot, buyers in slot_buyers.items()
            if len(buyers) >= HISTORY_BUNDLE_MIN_WALLETS
        }
        reference_price = events[0].price
        first_buys: dict[str, int] = {}
        for index, event in enumerate(events):
            if event.is_buy and event.wallet not in first_buys:
                first_buys[event.wallet] = index
        for wallet, entry_index in first_buys.items():
            entry = events[entry_index]
            if entry.slot is not None and entry.slot in bundled_slots:
                skipped_bundle_buys += 1
                continue
            if max_entry_runup_pct is not None and entry.price > reference_price * (
                1 + max_entry_runup_pct
            ):
                skipped_late_entries += 1
                continue
            pnl = _copy_pnl(events, entry_index, model)
            if pnl is not None and math.isfinite(pnl):
                wallet_outcomes[wallet].append((entry.timestamp, pnl))
    return wallet_outcomes, skipped_bundle_buys, skipped_late_entries


def discover_and_score_wallets(
    path: str | Path,
    *,
    model: CopyModel,
    top: int = 100,
    min_trades: int = HISTORY_MIN_TRADES,
    max_age_seconds: float = HISTORY_MAX_AGE_SECONDS,
    max_entry_runup_pct: float | None = None,
    as_of: float | None = None,
    min_score: float = 70.0,
) -> tuple[HistoryDiscovery, list[WalletScore]]:
    """Discover wallets from history and score them by composite metrics.

    Returns the raw discovery plus a list of ``WalletScore`` sorted descending
    by score, filtered to ``min_score`` and capped at ``top``.
    """
    reference_time = as_of if as_of is not None else datetime.now().timestamp()
    if not math.isfinite(reference_time) or max_age_seconds <= 0:
        raise ValueError("invalid smart-money history time range")
    trades, rows = _load_trades(
        Path(path), as_of=reference_time, max_age_seconds=max_age_seconds
    )
    by_mint: dict[str, list[HistoricalTrade]] = defaultdict(list)
    for trade in trades:
        by_mint[trade.mint].append(trade)

    wallet_pnls, skipped_bundle_buys, skipped_late_entries = _build_wallet_pnls(
        by_mint, model, max_entry_runup_pct
    )

    discovery = HistoryDiscovery(
        candidates=[],
        accepted_events=len(trades),
        rejected_rows=rows - len(trades),
        skipped_bundle_buys=skipped_bundle_buys,
        skipped_late_entries=skipped_late_entries,
    )
    scored = select_top_scored_wallets(
        discovery,
        wallet_pnls,
        min_score=min_score,
        top=top,
        min_trades=min_trades,
    )
    return discovery, scored


def walk_forward_wallets(  # noqa: PLR0913 - explicit validation inputs
    path: str | Path,
    *,
    model: CopyModel,
    max_entry_runup_pct: float | None = None,
    train_fraction: float = 0.7,
    min_train_trades: int = HISTORY_MIN_TRADES,
    min_test_trades: int = HISTORY_MIN_OOS_TRADES,
    min_train_score: float = 0.0,
    max_age_seconds: float = HISTORY_MAX_AGE_SECONDS,
    as_of: float | None = None,
) -> tuple[HistoryDiscovery, list[WalkForwardWallet]]:
    """Select wallets on earlier trades and require later, independent profits.

    Trades within one hold period of the split or data end are omitted so an
    exit cannot borrow prices from the other partition or an incomplete tail.
    """
    if (
        not WALK_FORWARD_MIN_TRAIN_FRACTION <= train_fraction < 1.0
        or min_train_trades < MIN_WALLET_SAMPLE
        or min_test_trades < MIN_WALLET_SAMPLE
        or not math.isfinite(min_train_score)
        or not math.isfinite(max_age_seconds)
        or max_age_seconds <= 0
    ):
        raise ValueError("invalid walk-forward wallet limits")  # noqa: TRY003
    reference_time = as_of if as_of is not None else datetime.now().timestamp()
    trades, rows = _load_trades(
        Path(path), as_of=reference_time, max_age_seconds=max_age_seconds
    )
    empty = HistoryDiscovery([], len(trades), rows - len(trades), 0, 0)
    if not trades:
        return empty, []

    split_index = int(len(trades) * train_fraction)
    if split_index < 1 or split_index >= len(trades):
        return empty, []
    split_time = trades[split_index].timestamp
    end_time = trades[-1].timestamp
    by_mint: dict[str, list[HistoricalTrade]] = defaultdict(list)
    for trade in trades:
        by_mint[trade.mint].append(trade)
    outcomes, skipped_bundles, skipped_late = _build_wallet_outcomes(
        by_mint, model, max_entry_runup_pct
    )

    scores: list[WalkForwardWallet] = []
    train_end = split_time - model.hold_seconds
    test_end = end_time - model.hold_seconds
    for wallet, wallet_rows in outcomes.items():
        train = [pnl for timestamp, pnl in wallet_rows if timestamp < train_end]
        test = [
            pnl for timestamp, pnl in wallet_rows if split_time <= timestamp <= test_end
        ]
        train_score = compute_wallet_score(wallet, train, min_trades=min_train_trades)
        if train_score is None:
            continue
        test_net = sum(test)
        test_without_best = test_net - max(test, default=0.0)
        scores.append(
            WalkForwardWallet(
                wallet=wallet,
                train_trades=len(train),
                train_score=train_score.score,
                train_win_rate=train_score.win_rate,
                train_net_without_best_sol=train_score.net_without_best_sol,
                test_trades=len(test),
                test_net_sol=test_net,
                test_net_without_best_sol=test_without_best,
                required_test_trades=min_test_trades,
            )
        )

    scores.sort(
        key=lambda score: (
            score.eligible,
            score.test_net_without_best_sol,
            score.test_trades,
        ),
        reverse=True,
    )
    discovery = HistoryDiscovery(
        [],
        len(trades),
        rows - len(trades),
        skipped_bundles,
        skipped_late,
    )
    return discovery, scores


@dataclass(frozen=True)
class WalletScore:
    """Composite score for a smart-money wallet, 0-100.

    Weights: win rate 40%, profit factor 30%, consistency 20%, avg PnL 10%.
    A wallet must have at least ``min_trades`` to be scored.
    """

    wallet: str
    trades: int
    net_sol: float
    net_without_best_sol: float
    win_rate: float
    profit_factor: float
    avg_pnl_sol: float
    consistency: float
    score: float


def _profit_factor(wins: list[float], losses: list[float]) -> float:
    gross_win = sum(w for w in wins if w > 0)
    gross_loss = abs(sum(loss for loss in losses if loss < 0))
    if gross_loss == 0:
        return float("inf") if gross_win > 0 else 0.0
    return gross_win / gross_loss


def compute_wallet_score(
    wallet: str,
    pnls: list[float],
    *,
    min_trades: int = HISTORY_MIN_TRADES,
) -> WalletScore | None:
    """Score a wallet from its copy PnL history. Returns None if too few trades."""
    if len(pnls) < min_trades:
        return None
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    net = sum(pnls)
    net_without_best = net - max(pnls)
    win_rate = len(wins) / len(pnls) * 100.0
    pf = _profit_factor(wins, losses)
    avg_pnl = net / len(pnls)
    consistency = min(len(pnls) / max(min_trades * 2, 1), 1.0) * 100.0

    # Normalize profit factor to 0-100 scale (cap at 3.0)
    pf_score = min(pf / 3.0, 1.0) * 100.0 if pf != float("inf") else 100.0
    # Normalize avg PnL to 0-100 (cap at +0.05 SOL per trade)
    avg_score = min(max(avg_pnl / 0.05, 0.0), 1.0) * 100.0

    score = win_rate * 0.40 + pf_score * 0.30 + consistency * 0.20 + avg_score * 0.10
    return WalletScore(
        wallet=wallet,
        trades=len(pnls),
        net_sol=net,
        net_without_best_sol=net_without_best,
        win_rate=win_rate,
        profit_factor=pf,
        avg_pnl_sol=avg_pnl,
        consistency=consistency,
        score=round(score, 2),
    )


def select_top_scored_wallets(
    _discovery: HistoryDiscovery,
    wallet_pnls: dict[str, list[float]],
    *,
    min_score: float = 70.0,
    top: int = 100,
    min_trades: int = HISTORY_MIN_TRADES,
) -> list[WalletScore]:
    """Rank discovered wallets by composite score, filtering by min_score.

    Only wallets with at least ``min_trades`` and score >= ``min_score`` are
    returned, sorted descending by score.
    """
    scored: list[WalletScore] = []
    for wallet, pnls in wallet_pnls.items():
        score = compute_wallet_score(wallet, pnls, min_trades=min_trades)
        if score is None:
            continue
        if score.score < min_score:
            continue
        scored.append(score)
    scored.sort(key=lambda s: s.score, reverse=True)
    return scored[:top]
