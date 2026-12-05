"""Smart-money copy backtest for pump.fun Mako JSONL.

The only published strategy with a positive *copier* return (arxiv 2601.08641,
WWW'26: +3%/coin after frictions) copies *proven* wallets while filtering
clusters/snipers/devs/bots. This module is the offline version:

  1. pull the proven-wallet leaderboard from three.ws public API
     (GET /api/pump/smart-money?leaderboard=1&min_coins=4),
     falling back to a self-computed reputation from the train window,
  2. on the untouched test window, copy the first buy of each coin made by a
     proven wallet, charging the full cost stack (venue fee + tip + slippage +
     constant-product impact),
  3. report net PnL with and without the best trade, plus a same-day random
     wallet baseline.

A wallet set counts as alpha only if the test result survives best-trade removal
and beats random. No funds move.

Live-trader features modelled in backtest:
  * position sizing by wallet score (score/100 multiplier, clamped [0.5, 1.5])
  * wallet cooldown before copying the same wallet again
  * max daily loss limit (stops opening new buys when breached)
  * trailing stop (SL trails peak price)
  * breakeven (SL moves to entry after +X% gain)
  * max concurrent open positions
  * max entry run-up filter
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from solders.pubkey import Pubkey

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from trading.indicators import rsi
from trading.smart_money_history import (
    CopyModel,
    copy_entry_fill,
    copy_exit_thresholds,
    copy_trade_pnl,
)

DEFAULT_FEE = 0.0125
_AVG_SECONDS = 3.0
WIN_RESERVE_SOL = 80.0
LAMPORTS = 1_000_000_000
THREE_WS_LEADERBOARD = (
    "https://three.ws/api/pump/smart-money?leaderboard=1&limit=100&min_coins=4"
)
SMART_MONEY_API_ENDPOINTS = [THREE_WS_LEADERBOARD]

# Position sizing: score/100 multiplier, clamped [0.5, 1.5]
SCORE_MIN_MULTIPLIER = 0.5
SCORE_MAX_MULTIPLIER = 1.5


def normalize_mint(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    candidate = value.strip().rstrip(".,;")
    try:
        return str(Pubkey.from_string(candidate))
    except (TypeError, ValueError):
        return None


def load_wallets_from_file(path: str) -> set[str]:
    """Load wallet addresses from a JSON or text file curated from internet research.

    JSON: a list of wallet strings, or an object with a "wallets" key.
    Text: one wallet address per line; blank lines and '#' comments are skipped.
    Returns an empty set on any read/parse error.
    """
    out: set[str] = set()
    try:
        with open(path, encoding="utf-8") as f:
            raw = f.read().strip()
    except (OSError, UnicodeDecodeError):
        return out
    if not raw:
        return out
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict):
            items = data.get("wallets", [])
        else:
            items = []
        for w in items:
            if isinstance(w, str) and w.strip():
                out.add(w.strip())
        return out
    except json.JSONDecodeError:
        pass
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        out.add(line)
    return out


def load_wallet_scores_from_file(path: str) -> dict[str, float]:
    """Load wallet -> score mapping from a JSON file.

    JSON: an object mapping wallet address to numeric score.
    Returns an empty dict on any read/parse error.
    """
    out: dict[str, float] = {}
    try:
        with open(path, encoding="utf-8") as f:
            raw = f.read().strip()
    except (OSError, UnicodeDecodeError):
        return out
    if not raw:
        return out
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            for k, v in data.items():
                if isinstance(k, str) and k.strip():
                    try:
                        out[k.strip()] = float(v)
                    except (TypeError, ValueError):
                        continue
    except json.JSONDecodeError:
        pass
    return out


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
class Entry:
    mint: str
    user: str
    price: float
    is_buy: bool
    index: int
    real_sol_reserves: float = 0.0
    timestamp: float | None = None
    slot: int | None = None


@dataclass
class Position:
    """An open copy position being tracked to exit."""

    mint: str
    user: str
    entry_fill: float
    entry_index: int
    entry_timestamp: float | None
    tp_price: float
    sl_price: float
    exit_index: int
    size_sol: float
    peak_price: float
    model: CopyModel
    breakeven_activated: bool = False


def _parse_timestamp(value: object) -> float | None:
    """Parse an ISO timestamp with timezone information, or return None."""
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


def load_entries(path: Path, max_lines: int | None = None) -> list[Entry]:
    entries: list[Entry] = []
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
        user = ev.get("user")
        price = ev.get("price")
        if not mint or not user or price in (None, 0):
            continue
        try:
            real_sol_reserves = float(ev.get("real_sol_reserves", 0)) / LAMPORTS
        except (TypeError, ValueError):
            real_sol_reserves = 0.0
        timestamp = _parse_timestamp(ev.get("timestamp"))
        raw_slot = ev.get("slot")
        slot = (
            raw_slot
            if isinstance(raw_slot, int) and not isinstance(raw_slot, bool)
            else None
        )
        index += 1
        entries.append(
            Entry(
                mint=mint,
                user=str(user),
                price=price,
                is_buy=ev.get("txType") == "buy",
                index=index,
                real_sol_reserves=real_sol_reserves,
                timestamp=timestamp,
                slot=slot,
            )
        )
    if entries and all(entry.timestamp is not None for entry in entries):
        entries.sort(key=lambda entry: (entry.timestamp, entry.index))
        for index, entry in enumerate(entries, start=1):
            entry.index = index
    return entries


def fetch_proven_wallets(limit: int = 100, min_score: float = 70.0) -> set[str]:
    """Pull proven wallets from public smart-money leaderboards.

    Tries each endpoint in SMART_MONEY_API_ENDPOINTS in order and merges the
    results. Returns an empty set if every endpoint fails, so the caller can
    fall back to self-computed reputation or a local wallets file.
    """
    out: set[str] = set()
    uncopyable_labels = {
        "sniper",
        "dev",
        "bot",
        "micro",
        "cluster",
        "lucky_hit",
        "small_sample",
        "inactive",
    }
    for url in SMART_MONEY_API_ENDPOINTS:
        try:
            req = urllib.request.Request(
                f"{url}&limit={limit}" if "limit=" not in url else url,
                headers={"User-Agent": "pump-bot/1.0"},
            )
            with urllib.request.urlopen(req, timeout=15) as r:
                data = json.loads(r.read().decode())
        except (urllib.error.URLError, OSError, json.JSONDecodeError, ValueError):
            continue
        rows = data if isinstance(data, list) else data.get("wallets", [])
        for row in rows:
            if not isinstance(row, dict):
                continue
            labels = row.get("labels")
            if labels is None:
                labels = [row.get("label")] if row.get("label") else []
            if any(str(label).lower() in uncopyable_labels for label in labels):
                continue
            score = row.get("score")
            if score is None:
                score = row.get("smart_money_score")
            if score is not None and score < min_score:
                continue
            wallet = row.get("wallet")
            if wallet:
                out.add(str(wallet))
    return out


@dataclass
class WalletStat:
    wins: int = 0
    duds: int = 0
    dumps: int = 0
    judged: int = 0

    def score(self) -> float:
        total = self.wins + self.duds
        if total == 0:
            return 0.0
        win_rate = self.wins / total * 100
        dump_rate = self.dumps / total * 100
        confidence = min(self.judged / 12, 1.0)
        return max(0.0, (win_rate - dump_rate * 0.4) * confidence)


def build_reputation(
    entries: list[Entry], outcomes: dict[str, bool]
) -> dict[str, WalletStat]:
    first_buyer: dict[str, str] = {}
    for e in entries:
        if e.is_buy and e.mint not in first_buyer:
            first_buyer[e.mint] = e.user
    stats: dict[str, WalletStat] = {}
    for mint, won in outcomes.items():
        user = first_buyer.get(mint)
        if not user:
            continue
        s = stats.setdefault(user, WalletStat())
        s.judged += 1
        if won:
            s.wins += 1
        else:
            s.duds += 1
    return stats


def judge(entries: list[Entry]) -> dict[str, bool]:
    peak_reserve: dict[str, float] = {}
    for e in entries:
        peak_reserve[e.mint] = max(peak_reserve.get(e.mint, 0.0), e.real_sol_reserves)
    return {m: reserve >= WIN_RESERVE_SOL for m, reserve in peak_reserve.items()}


def select_wallets(
    entries: list[Entry],
    use_api: bool,
    top: int,
    min_score: float,
    wallets_file: str | None = None,
    wallet_scores_file: str | None = None,
) -> tuple[set[str], dict[str, float]]:
    """Return (wallet set, wallet -> score mapping).

    Score sources in priority order: wallet_scores_file (if provided),
    API leaderboard scores, self-computed reputation, default 100.0.
    """
    file_wallets = load_wallets_from_file(wallets_file) if wallets_file else set()
    file_scores = load_wallet_scores_from_file(wallet_scores_file) if wallet_scores_file else {}

    if use_api:
        api = fetch_proven_wallets(limit=top * 2, min_score=min_score)
        if api:
            combined = api | file_wallets
            selected = set(list(combined)[:top])
            scores: dict[str, float] = {}
            for w in selected:
                if w in file_scores:
                    scores[w] = file_scores[w]
                else:
                    scores[w] = 100.0
            return selected, scores
    if file_wallets:
        selected = set(list(file_wallets)[:top])
        scores = {}
        for w in selected:
            if w in file_scores:
                scores[w] = file_scores[w]
            else:
                scores[w] = 100.0
        return selected, scores
    # fallback: self-computed reputation from the train window
    ranked = sorted(
        build_reputation(entries, judge(entries)).items(),
        key=lambda kv: kv[1].score(),
        reverse=True,
    )
    selected = {
        w for w, _s in ranked[:top] if ranked and ranked[0][1].score() >= min_score
    }
    scores = {w: s.score() for w, s in ranked if w in selected}
    return selected, scores


def _position_size_multiplier(
    wallet: str, wallet_scores: dict[str, float], enabled: bool
) -> float:
    """Scale buy amount by wallet score (1.0 at score 100, clamped [0.5, 1.5])."""
    if not enabled:
        return 1.0
    score = wallet_scores.get(wallet)
    if score is None:
        return 1.0
    multiplier = score / 100.0
    return max(SCORE_MIN_MULTIPLIER, min(SCORE_MAX_MULTIPLIER, multiplier))


def _make_position_model(
    base: CopyModel, size_sol: float
) -> CopyModel:
    """Build a CopyModel with the same cost params but a different size_sol."""
    return CopyModel(
        size_sol=size_sol,
        fee=base.fee,
        tip_sol=base.tip_sol,
        buy_slippage=base.buy_slippage,
        sell_slippage=base.sell_slippage,
        impact_per_sol=base.impact_per_sol,
        take_profit=base.take_profit,
        stop_loss=base.stop_loss,
        hold_seconds=base.hold_seconds,
    )


def copy_backtest(
    entries: list[Entry],
    proven: set[str],
    wallet_scores: dict[str, float],
    size_sol: float,
    fee: float,
    tip_sol: float,
    slippage: float,
    impact_per_sol: float,
    tp: float,
    sl: float,
    hold_seconds: float,
    max_entry_runup_pct: float | None = None,
    reference_prices: dict[str, float] | None = None,
    cooldown_seconds: float = 0.0,
    max_daily_loss_sol: float | None = None,
    wallet_score_multiplier: bool = True,
    trailing_stop_percentage: float | None = None,
    breakeven_after_percentage: float | None = None,
    max_open_positions: int = 1,
    rsi_period: int | None = None,
    rsi_exit_below: float | None = None,
    rsi_exit_above: float | None = None,
) -> tuple[int, int, float, list[float]]:
    """Copy the first buy of each coin made by a proven wallet in `entries`.

    Models live-trader features: position sizing, cooldown, daily loss limit,
    trailing stop, breakeven, max open positions.
    """
    base_model = CopyModel(
        size_sol=size_sol,
        fee=fee,
        tip_sol=tip_sol,
        buy_slippage=slippage,
        sell_slippage=slippage,
        impact_per_sol=impact_per_sol,
        take_profit=tp,
        stop_loss=sl,
        hold_seconds=hold_seconds,
    )
    if max_entry_runup_pct is not None and (
        isinstance(max_entry_runup_pct, bool)
        or not math.isfinite(max_entry_runup_pct)
        or max_entry_runup_pct < 0
    ):
        raise ValueError("max_entry_runup_pct must be finite and non-negative")

    seen: set[str] = set()
    pending: list[Position] = []
    first_prices = dict(reference_prices or {})
    last_copy_by_wallet: dict[str, float] = {}
    session_realized_pnl: float = 0.0
    open_positions = 0

    for e in entries:
        reference_price = first_prices.setdefault(e.mint, e.price)
        if not e.is_buy or e.user not in proven or e.mint in seen:
            continue
        if max_entry_runup_pct is not None and e.price > reference_price * (
            1 + max_entry_runup_pct
        ):
            continue
        # Cooldown check
        if cooldown_seconds > 0:
            last = last_copy_by_wallet.get(e.user)
            if last is not None and e.timestamp is not None:
                if e.timestamp - last < cooldown_seconds:
                    continue
        # Daily loss limit check
        if max_daily_loss_sol is not None and session_realized_pnl <= -abs(
            max_daily_loss_sol
        ):
            break
        # Max open positions check
        if open_positions >= max_open_positions:
            continue
        # Position sizing by wallet score
        multiplier = _position_size_multiplier(
            e.user, wallet_scores, wallet_score_multiplier
        )
        actual_size = size_sol * multiplier

        pos_model = _make_position_model(base_model, actual_size)
        fill = copy_entry_fill(e.price, pos_model)
        tp_price, sl_price = copy_exit_thresholds(fill, pos_model)
        seen.add(e.mint)
        open_positions += 1
        last_copy_by_wallet[e.user] = (
            e.timestamp if e.timestamp is not None else __import__("time").time()
        )
        pending.append(
            Position(
                mint=e.mint,
                user=e.user,
                entry_fill=fill,
                entry_index=e.index,
                entry_timestamp=e.timestamp,
                tp_price=tp_price,
                sl_price=sl_price,
                exit_index=e.index + int(hold_seconds / _AVG_SECONDS),
                size_sol=actual_size,
                peak_price=e.price,
                model=pos_model,
            )
        )

    wins = losses = 0
    net = 0.0
    pnls: list[float] = []
    last_price: dict[str, float] = {}
    last_index: dict[str, int] = {}
    price_history: dict[str, list[float]] = {}

    for e in entries:
        last_price[e.mint] = e.price
        last_index[e.mint] = e.index
        price_history.setdefault(e.mint, []).append(e.price)
        current_price = e.price
        current_time = e.timestamp if e.timestamp is not None else __import__("time").time()

        for pos in list(pending):
            if pos.mint != e.mint or e.index <= pos.entry_index:
                continue
            price = current_price

            # Update peak price for trailing stop
            pos.peak_price = max(pos.peak_price, price)

            # Breakeven: move SL to entry after +X% gain
            effective_sl = pos.sl_price
            if (
                breakeven_after_percentage is not None
                and not pos.breakeven_activated
                and price >= pos.entry_fill * (1 + breakeven_after_percentage)
            ):
                effective_sl = pos.entry_fill
                pos.breakeven_activated = True

            # Trailing stop: SL trails peak price
            if trailing_stop_percentage is not None:
                trailing_sl = pos.peak_price * (1 - trailing_stop_percentage)
                effective_sl = max(effective_sl, trailing_sl)

            tp_hit = price >= pos.tp_price
            sl_hit = price <= effective_sl
            rsi_hit = False
            if rsi_period and (rsi_exit_below is not None or rsi_exit_above is not None):
                value = rsi(price_history.get(e.mint, []), rsi_period)
                if value is not None:
                    rsi_hit = (
                        rsi_exit_below is not None and value <= rsi_exit_below
                    ) or (rsi_exit_above is not None and value >= rsi_exit_above)
            if pos.entry_timestamp is not None and e.timestamp is not None:
                age_reached = e.timestamp - pos.entry_timestamp >= hold_seconds
            else:
                age_reached = e.index >= pos.exit_index

            if not (tp_hit or sl_hit or rsi_hit or age_reached):
                continue

            exit_price = (
                price
                if (tp_hit or sl_hit or rsi_hit)
                else last_price.get(e.mint, price)
            )
            pnl = copy_trade_pnl(pos.entry_fill, exit_price, pos.model)
            net += pnl
            pnls.append(pnl)
            session_realized_pnl += pnl
            open_positions = max(0, open_positions - 1)
            if pnl > 0:
                wins += 1
            else:
                losses += 1
            pending.remove(pos)

    # close anything still open at end-of-data
    for pos in pending:
        if last_index.get(pos.mint, 0) <= pos.entry_index:
            continue
        price = last_price.get(pos.mint, 0.0)
        if price <= 0:
            continue
        pnl = copy_trade_pnl(pos.entry_fill, price, pos.model)
        net += pnl
        pnls.append(pnl)
        session_realized_pnl += pnl
        open_positions = max(0, open_positions - 1)
        if pnl > 0:
            wins += 1
        else:
            losses += 1

    return wins, losses, net, pnls


def random_baseline(
    entries: list[Entry],
    proven: set[str],
    wallet_scores: dict[str, float],
    size_sol: float,
    fee: float,
    tip_sol: float,
    slippage: float,
    impact_per_sol: float,
    tp: float,
    sl: float,
    hold_seconds: float,
    max_entry_runup_pct: float | None = None,
    reference_prices: dict[str, float] | None = None,
    cooldown_seconds: float = 0.0,
    max_daily_loss_sol: float | None = None,
    wallet_score_multiplier: bool = True,
    trailing_stop_percentage: float | None = None,
    breakeven_after_percentage: float | None = None,
    max_open_positions: int = 1,
) -> tuple[int, int, float, list[float]]:
    """Copy the same number of random wallets from the same entries."""
    all_users = sorted({e.user for e in entries})
    sample_size = min(len(proven), len(all_users))
    rnd = set(
        sorted(
            all_users,
            key=lambda user: hashlib.sha256(f"baseline:{user}".encode()).digest(),
        )[:sample_size]
    )
    rnd_scores = {u: wallet_scores.get(u, 100.0) for u in rnd}
    return copy_backtest(
        entries,
        rnd,
        rnd_scores,
        size_sol,
        fee,
        tip_sol,
        slippage,
        impact_per_sol,
        tp,
        sl,
        hold_seconds,
        max_entry_runup_pct,
        reference_prices,
        cooldown_seconds,
        max_daily_loss_sol,
        wallet_score_multiplier,
        trailing_stop_percentage,
        breakeven_after_percentage,
        max_open_positions,
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="Smart-money copy backtest")
    ap.add_argument("path")
    ap.add_argument("--train-frac", type=float, default=0.7)
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--min-score", type=float, default=70.0)
    ap.add_argument(
        "--use-api",
        action="store_true",
        default=False,
        help="Fetch proven wallets from three.ws API (default: use reputation from data)",
    )
    ap.add_argument("--size", type=float, default=0.05)
    ap.add_argument("--fee", type=float, default=DEFAULT_FEE)
    ap.add_argument("--tip", type=float, default=0.0005)
    ap.add_argument("--slippage", type=float, default=0.01)
    ap.add_argument("--impact", type=float, default=0.5)
    ap.add_argument("--tp", type=float, default=1.0)
    ap.add_argument("--sl", type=float, default=0.5)
    ap.add_argument("--hold-seconds", type=float, default=120.0)
    ap.add_argument(
        "--max-entry-runup-pct",
        type=float,
        default=None,
        help="Skip entries more than this fraction above the first observed price",
    )
    ap.add_argument("--max-lines", type=int, default=None)
    ap.add_argument(
        "--wallets-file",
        type=str,
        default=None,
        help="File of extra proven wallet addresses (JSON list or one-per-line text)",
    )
    ap.add_argument(
        "--wallet-scores-file",
        type=str,
        default=None,
        help="JSON file mapping wallet address to numeric score for position sizing",
    )
    ap.add_argument(
        "--cooldown-seconds",
        type=float,
        default=300.0,
        help="Seconds before copying the same wallet again (0 disables)",
    )
    ap.add_argument(
        "--max-daily-loss",
        type=float,
        default=None,
        help="Stop opening new buys when session realized PnL <= this (SOL)",
    )
    ap.add_argument(
        "--no-wallet-score-multiplier",
        action="store_true",
        default=False,
        help="Disable position sizing by wallet score",
    )
    ap.add_argument(
        "--trailing-stop",
        type=float,
        default=None,
        help="Trailing stop percentage (e.g. 0.15 = 15% below peak)",
    )
    ap.add_argument(
        "--breakeven-after",
        type=float,
        default=None,
        help="Move SL to entry after +X% gain (e.g. 0.5 = 50%)",
    )
    ap.add_argument(
        "--max-open-positions",
        type=int,
        default=1,
        help="Maximum concurrent open positions",
    )
    args = ap.parse_args()

    entries = load_entries(Path(args.path), args.max_lines)
    with_wallet = [e for e in entries if e.user]
    if not with_wallet:
        print("no wallet field in records; re-collect with updated collect_mako.py")
        return 1

    cut = int(len(with_wallet) * args.train_frac)
    train = with_wallet[:cut]
    test = with_wallet[cut:]
    first_seen_prices: dict[str, float] = {}
    for entry in train:
        first_seen_prices.setdefault(entry.mint, entry.price)

    proven, wallet_scores = select_wallets(
        train,
        args.use_api,
        args.top,
        args.min_score,
        args.wallets_file,
        args.wallet_scores_file,
    )
    print(f"entries={len(with_wallet)} train={len(train)} test={len(test)}")
    print(f"proven_wallets={len(proven)}")

    w, l, net, pnls = copy_backtest(
        test,
        proven,
        wallet_scores,
        args.size,
        args.fee,
        args.tip,
        args.slippage,
        args.impact,
        args.tp,
        args.sl,
        args.hold_seconds,
        args.max_entry_runup_pct,
        first_seen_prices,
        args.cooldown_seconds,
        args.max_daily_loss,
        not args.no_wallet_score_multiplier,
        args.trailing_stop,
        args.breakeven_after,
        args.max_open_positions,
    )
    best = max(pnls) if pnls else 0.0
    print(
        f"proven copy test: n={len(pnls)} wins={w} losses={l} "
        f"net={net:.6f} without_best={net - best:.6f}"
    )

    w2, l2, net2, pnls2 = random_baseline(
        test,
        proven,
        wallet_scores,
        args.size,
        args.fee,
        args.tip,
        args.slippage,
        args.impact,
        args.tp,
        args.sl,
        args.hold_seconds,
        args.max_entry_runup_pct,
        first_seen_prices,
        args.cooldown_seconds,
        args.max_daily_loss,
        not args.no_wallet_score_multiplier,
        args.trailing_stop,
        args.breakeven_after,
        args.max_open_positions,
    )
    print(f"random copy test: n={len(pnls2)} wins={w2} losses={l2} net={net2:.6f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
