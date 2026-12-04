# Pump.fun backtest data

## Free live collection

`tools/collect_mako.py` listens to the public Solana WebSocket and appends
successful, SOL-quoted Pump.fun curve trades to Mako JSONL. It records the
on-chain timestamp, price, side, mint, trader, reserves, signature, and slot.
It does not read `.env`, require an API key, or submit transactions.

```powershell
uv run tools/collect_mako.py --hours 24 --output rec_free.jsonl
```

The public RPC is rate-limited and has no completeness guarantee. This collects
new events only; it cannot backfill past trades. Keep the collector running to
build a local dataset, and retain your existing files for offline backtests.
Non-SOL quote trades and reverted transactions are excluded so their prices
cannot be mislabeled as SOL prices.

## Smart-money wallet discovery

The `smart_money.history_file` bot setting can point to this JSONL file. The
smart-money copy trader uses only the latest seven days of SOL-quoted trades.
It simulates first buys per mint with venue fees, modeled tips, separate buy and
sell slippage, price impact, network fees and configured priority fees. It
splits that timeline chronologically: a wallet needs at least 12 training
trades, positive training PnL after removing its best trade, at least five later
holdout trades, and positive holdout PnL after removing its best trade. Entries
within one maximum holding period of the split or data end are excluded. This
gate applies to API, file, history and auto-discovered wallets; when the history
source is unavailable or no wallet passes, new buys are blocked.

History scoring excludes a first buy when three or more distinct wallets bought
the same mint in the same slot, a bundle-like coordination heuristic. Live
signals also skip the token creator, buys in the token's creation slot, and
entries more than `smart_money.max_entry_runup_pct` above the first observed
trade price (default 50%). That reference is the first trade the bot or
collector observed, not necessarily the token's launch price.

These are conservative filters, not proof of manipulation or evidence of
future profitability. The local collector has no completeness guarantee, the
same-slot signal can be ambiguous, and its cost model is an estimate. The bot
reports source counts and skips stale leaderboard entries whose
`last_active_at` is more than seven days old. Keep this in paper/offline
validation until the history covers multiple market conditions.

`tools/backtest_all.py` accepts `--buy-slippage` and `--sell-slippage` plus
network and priority fee estimates. Use the live values when evaluating a bot;
the legacy `--slippage` option remains as a symmetric fallback.

## Optional historical download

`tools/download_bitquery_pumpfun.py` downloads bounded Pump.fun trade history
from Bitquery. **Requests may consume account credits; do not use this tool if
you require a zero-cost workflow.** It writes the existing Mako JSONL format and
keeps SOL-quoted trades.

Bitquery documents individual Pump.fun trades in its Trading API for roughly
the latest 30 days. Older single-trade history is available as a Bitquery Data
Store export; archive queries may require a paid add-on. Check the [Bitquery
pricing and data-store terms](https://bitquery.io/pricing) before requesting a
large export.

### Configure and download

Create a Bitquery access token in the Bitquery account dashboard, then make it
available to the process as `BITQUERY_ACCESS_TOKEN` using a local secret manager
or your operating system's environment-variable settings. Do not put the token
in a command, source file, YAML config, or commit.

Start with a small, explicit request cap:

```powershell
uv run tools/download_bitquery_pumpfun.py --days 30 --page-size 1000 --max-pages 1 --output rec_bitquery_sample.jsonl
```

Each page is a separate API request and may consume account credits. The
required `--max-pages` bounds the maximum requested rows. Increase it only after
checking the account's plan and the sample output. The tool refuses to replace
an existing output unless `--overwrite` is passed.

### Backtest

Run the chronological entry-signal evaluation on the downloaded file:

```powershell
uv run tools/alpha_mako.py rec_bitquery_sample.jsonl --train-frac 0.7 --size 0.05 --tp 1.0 --hold-seconds 120
```

Use the downloaded rows as an additional time window, not as proof of
profitability. Bitquery's trade rows do not include Pump.fun bonding-curve
reserve snapshots, so reserve-based reputation scoring in
`tools/smart_money_mako.py` is not available from this export alone. For
wallet-copy analysis, use the transaction trader addresses and independently
defined, chronological outcome labels.
