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
smart-money copy trader uses only the latest seven days of SOL-quoted trades,
simulates the configured buy size and TP/SL/hold exits with the fee, tip,
slippage, and price-impact assumptions used by the backtest, and merges
qualifying wallets with the public Three.ws leaderboard and the optional wallet
file. Each wallet is scored on its first buy per mint, even when another wallet
bought that mint earlier. A history candidate needs at least 12 closed simulated
trades and must remain net profitable after its best trade is removed.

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
