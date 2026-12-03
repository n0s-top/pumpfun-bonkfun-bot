#!/usr/bin/env python3
"""Filter smart-money wallets by proven reputation (fast, single pass).

Uses the Mako judge (a coin "wins" if its peak SOL reserve reached 80) and
attributes each coin to its first buyer. Keeps wallets with a real winning
record (>= MIN_WINS wins and win-rate >= MIN_WIN_RATE), ranked by score.
Preserves a curated comment header; drops wallets with no proven edge.
"""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).parent.parent))

from tools.smart_money_mako import build_reputation, judge, load_entries

DATA_FILES = [
    "rec_free.jsonl",
    "rec_overnight_20261202.jsonl",
    "rec_sm_backtest.jsonl",
    "rec_sm_test.jsonl",
]

TOP = 100
MIN_WINS = 2
MIN_WIN_RATE = 0.50


def load_candidate_wallets(path: Path) -> list[str]:
    out, seen = [], set()
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and line not in seen:
            seen.add(line)
            out.append(line)
    return out


def main() -> int:
    candidates = load_candidate_wallets(Path("bots/smart_money_wallets.txt"))
    candidate_set = set(candidates)

    all_entries = []
    for name in DATA_FILES:
        p = Path(name)
        if p.is_file():
            all_entries.extend(load_entries(p))
    print(f"Loaded {len(all_entries)} entries, {len(candidates)} candidates")

    outcomes = judge(all_entries)
    rep = build_reputation(all_entries, outcomes)

    kept = []
    for w in candidates:
        s = rep.get(w)
        if s is None:
            continue
        total = s.wins + s.duds
        if total == 0:
            continue
        win_rate = s.wins / total
        if s.wins >= MIN_WINS and win_rate >= MIN_WIN_RATE:
            kept.append((w, s.score(), s.wins, s.duds, win_rate))

    kept.sort(key=lambda x: (x[4], x[1]), reverse=True)
    kept = kept[:TOP]
    print(f"\nKept {len(kept)}/{len(candidates)} wallets (>= {MIN_WINS} wins, WR >= {MIN_WIN_RATE:.0%}):")
    print(f"{'Wallet':<45} {'Score':>6} {'W':>4} {'L':>4} {'WR':>6}")
    for w, score, wins, duds, wr in kept:
        print(f"{w:<45} {score:>6.1f} {wins:>4} {duds:>4} {wr:>6.0%}")

    out = Path("bots/smart_money_wallets.txt")
    lines = [
        "# Filtered smart-money wallets by proven reputation (Mako judge, all data).",
        f"# Kept {len(kept)}/{len(candidates)}: >= {MIN_WINS} wins, win-rate >= {MIN_WIN_RATE:.0%}.",
        f"# Regenerated {__import__('datetime').datetime.utcnow().isoformat()}Z.",
        "",
    ]
    for w, score, wins, duds, wr in kept:
        lines.append(f"# score={score:.0f} {wins}W/{duds}L WR={wr:.0%}")
        lines.append(w)
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"\nWrote {len(kept)} wallets to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())