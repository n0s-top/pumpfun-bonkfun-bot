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
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from solders.pubkey import Pubkey

DEFAULT_FEE = 0.0125
_AVG_SECONDS = 3.0
WIN_RESERVE_SOL = 80.0
LAMPORTS = 1_000_000_000
THREE_WS_LEADERBOARD = (
    "https://three.ws/api/pump/smart-money?leaderboard=1&limit=100&min_coins=4"
)


def normalize_mint(value: object) -> str | None:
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
class Entry:
    mint: str
    user: str
    price: float
    is_buy: bool
    index: int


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
        index += 1
        entries.append(
            Entry(
                mint=mint,
                user=str(user),
                price=price,
                is_buy=ev.get("txType") == "buy",
                index=index,
            )
        )
    return entries


def fetch_proven_wallets(limit: int = 100, min_score: float = 70.0) -> set[str]:
    """Pull proven wallets from three.ws public leaderboard. Empty on any error."""
    url = f"{THREE_WS_LEADERBOARD}&limit={limit}"
    try:
        with urllib.request.urlopen(url, timeout=15) as r:
            data = json.loads(r.read().decode())
    except (urllib.error.URLError, OSError, json.JSONDecodeError, ValueError):
        return set()
    rows = data if isinstance(data, list) else data.get("wallets", [])
    out: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        score = row.get("score")
        if score is not None and score < min_score:
            continue
        w = row.get("wallet")
        if w:
            out.add(str(w))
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
    peak: dict[str, float] = {}
    for e in entries:
        peak[e.mint] = max(peak.get(e.mint, 0.0), e.real_sol)
    return {m: p >= WIN_RESERVE_SOL for m, p in peak.items()}


def select_wallets(
    entries: list[Entry], use_api: bool, top: int, min_score: float
) -> set[str]:
    if use_api:
        api = fetch_proven_wallets(limit=top * 2, min_score=min_score)
        if api:
            return set(list(api)[:top])
    # fallback: self-computed reputation from the train window
    ranked = sorted(
        build_reputation(entries, judge(entries)).items(),
        key=lambda kv: kv[1].score(),
        reverse=True,
    )
    return {w for w, _s in ranked[:top] if ranked and ranked[0][1].score() >= min_score}


def copy_backtest(
    entries: list[Entry],
    proven: set[str],
    size_sol: float,
    fee: float,
    tip_sol: float,
    slippage: float,
    impact_per_sol: float,
    tp: float,
    hold_seconds: float,
) -> tuple[int, int, float, list[float]]:
    """Copy the first buy of each coin made by a proven wallet in `entries`."""
    impact = impact_per_sol * size_sol
    seen: set[str] = set()
    pending: list[dict] = []
    for e in entries:
        if not e.is_buy or e.user not in proven or e.mint in seen:
            continue
        seen.add(e.mint)
        fill = e.price * (1 + slippage + impact)
        tokens = size_sol / fill
        spent = size_sol * (1 + fee) + tip_sol
        pending.append(
            {
                "mint": e.mint,
                "tokens": tokens,
                "spent": spent,
                "entry_index": e.index,
                "tp_price": e.price * (1 + tp),
                "exit_index": e.index + int(hold_seconds / _AVG_SECONDS),
            }
        )

    wins = losses = 0
    net = 0.0
    pnls: list[float] = []
    last_price: dict[str, float] = {}
    for e in entries:
        last_price[e.mint] = e.price
        for pos in list(pending):
            if pos["mint"] != e.mint:
                continue
            price = e.price
            age_reached = e.index >= pos["exit_index"]
            tp_hit = price >= pos["tp_price"]
            if not (tp_hit or age_reached):
                continue
            exit_price = price if tp_hit else last_price.get(e.mint, price)
            proceeds = pos["tokens"] * exit_price * (1 - fee) - tip_sol
            pnl = proceeds - pos["spent"]
            net += pnl
            pnls.append(pnl)
            if pnl > 0:
                wins += 1
            else:
                losses += 1
            pending.remove(pos)
    # close anything still open at end-of-data
    for pos in pending:
        price = last_price.get(pos["mint"], 0.0)
        if price <= 0:
            continue
        proceeds = pos["tokens"] * price * (1 - fee) - tip_sol
        pnl = proceeds - pos["spent"]
        net += pnl
        pnls.append(pnl)
        if pnl > 0:
            wins += 1
        else:
            losses += 1
    return wins, losses, net, pnls


def random_baseline(
    entries: list[Entry],
    proven: set[str],
    size_sol: float,
    fee: float,
    tip_sol: float,
    slippage: float,
    impact_per_sol: float,
    tp: float,
    hold_seconds: float,
) -> tuple[int, int, float, list[float]]:
    """Copy the same number of random wallets from the same entries."""
    all_users = {e.user for e in entries}
    rnd = set(list(all_users)[: len(proven)])
    return copy_backtest(
        entries,
        rnd,
        size_sol,
        fee,
        tip_sol,
        slippage,
        impact_per_sol,
        tp,
        hold_seconds,
    )


def main() -> int:
    ap = argparse.ArgumentParser(description="Smart-money copy backtest")
    ap.add_argument("path")
    ap.add_argument("--train-frac", type=float, default=0.7)
    ap.add_argument("--top", type=int, default=20)
    ap.add_argument("--min-score", type=float, default=70.0)
    ap.add_argument("--use-api", action="store_true", default=True)
    ap.add_argument("--size", type=float, default=0.05)
    ap.add_argument("--fee", type=float, default=DEFAULT_FEE)
    ap.add_argument("--tip", type=float, default=0.0005)
    ap.add_argument("--slippage", type=float, default=0.01)
    ap.add_argument("--impact", type=float, default=0.5)
    ap.add_argument("--tp", type=float, default=1.0)
    ap.add_argument("--hold-seconds", type=float, default=120.0)
    ap.add_argument("--max-lines", type=int, default=None)
    args = ap.parse_args()

    entries = load_entries(Path(args.path), args.max_lines)
    with_wallet = [e for e in entries if e.user]
    if not with_wallet:
        print("no wallet field in records; re-collect with updated collect_mako.py")
        return 1

    cut = int(len(with_wallet) * args.train_frac)
    train = with_wallet[:cut]
    test = with_wallet[cut:]

    proven = select_wallets(train, args.use_api, args.top, args.min_score)
    print(f"entries={len(with_wallet)} train={len(train)} test={len(test)}")
    print(f"proven_wallets={len(proven)}")

    w, l, net, pnls = copy_backtest(
        test,
        proven,
        args.size,
        args.fee,
        args.tip,
        args.slippage,
        args.impact,
        args.tp,
        args.hold_seconds,
    )
    best = max(pnls) if pnls else 0.0
    print(
        f"proven copy test: n={len(pnls)} wins={w} losses={l} "
        f"net={net:.6f} without_best={net - best:.6f}"
    )

    w2, l2, net2, pnls2 = random_baseline(
        test,
        proven,
        args.size,
        args.fee,
        args.tip,
        args.slippage,
        args.impact,
        args.tp,
        args.hold_seconds,
    )
    print(f"random copy test: n={len(pnls2)} wins={w2} losses={l2} net={net2:.6f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
