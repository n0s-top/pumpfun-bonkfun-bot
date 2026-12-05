"""Full-screen terminal dashboard for the enabled bot, made for streaming.

Reads only local files (the newest bot log, trades.log and the positions file),
so it never touches the wallet or the RPC. The bot it follows is the one whose
YAML says ``enabled: true`` (falls back to ``bot-copy-smw``); run it next to the
bot:

    python stream.py
    python stream.py --once   # print one frame and exit (for testing)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections import deque
from datetime import UTC, datetime
from pathlib import Path

from rich.align import Align
from rich.console import Console, Group
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

REPO_ROOT = Path(__file__).resolve().parent
LOG_DIR = REPO_ROOT / "logs"
TRADES_FILE = REPO_ROOT / "trades" / "trades.log"
DEFAULT_BOT = "bot-copy-smw"
POLL_SECONDS = 0.5
FEED_LINES = 13
ALIVE_WINDOW_SECONDS = 35
NARROW_WIDTH = 110


def _detect_active_bot() -> tuple[str, str]:
    """Return ``(bot_name, strategy)`` of the enabled bot.

    Picks the first ``bots/*.yaml`` whose ``enabled`` is ``true`` so the
    dashboard follows whatever ``pump_bot`` will run. Falls back to
    ``DEFAULT_BOT`` when none is enabled or PyYAML is missing.
    """
    try:
        import yaml  # noqa: PLC0415
    except ImportError:
        return DEFAULT_BOT, "smart_money_copy"
    for path in sorted((REPO_ROOT / "bots").glob("*.yaml")):
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, ValueError):
            continue
        if data.get("enabled") is True:
            name = str(data.get("name") or path.stem)
            return name, str(data.get("strategy") or "universal")
    return DEFAULT_BOT, "smart_money_copy"


LINE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) - (\S+) - (\w+) - (.*)$")
NEW_TOKEN_RE = re.compile(r"New token (.+?) \((\w{8})\.\.\.\) tracking")
FIRST_BUY_RE = re.compile(
    r"First buy on (\w{8})\.\.\. by (\w{8})\.\.\. proven=(True|False)"
)
COPYING_RE = re.compile(
    r"Copying proven wallet buy on (\w{8})\.\.\. spending ([\d.]+) SOL"
)
COPY_OK_RE = re.compile(r"Copy buy succeeded on (\w{8})")
COPY_FAIL_RE = re.compile(r"Copy buy failed on (\w{8})\.\.\.: (.*)")
SKIP_RE = re.compile(r"Skipping smart-money signal on (\w{8})\.\.\.: (.*)")
EXIT_RE = re.compile(r"Exit condition met for (.*?): (.*)")
FINAL_PNL_RE = re.compile(r"Final PnL: ([+-]?[\d.]+)% \(([+-]?[\d.]+) SOL")
BALANCE_RE = re.compile(r"Wallet balance: ([\d.]+) SOL")
SOURCES_RE = re.compile(
    r"Smart-money wallet sources: API=(\d+), file=(\d+), history=(\d+), active=(\d+)"
)
# The trader logs this only in paper mode; its presence means no real funds move.
PAPER_RE = re.compile(r"DRY RUN mode: simulating")
# universal (sniper) log lines
U_NEW_RE = re.compile(r"New token detected: (.+?) \((\w+)\) on \w+: mint (\w+)")
U_BUY_RE = re.compile(r"Successfully bought (.+?) on \w+")
U_POS_RE = re.compile(r"Created position: Position\((.+?):")
U_TPSL_RE = re.compile(r"(Take profit target|Stop loss target): ([\d.eE+-]+) SOL")

KIND_STYLE = {
    "new": ("cyan", "·"),
    "proven": ("bold green", "★"),
    "copy": ("bold cyan", "▲"),
    "buy": ("bold green", "✔"),
    "fail": ("bold red", "✖"),
    "skip": ("yellow", "→"),
    "exit": ("magenta", "■"),
    "win": ("bold green", "●"),
    "loss": ("bold red", "●"),
    "info": ("blue", "•"),
    "error": ("bold red", "!"),
}


def _fmt_duration(seconds: float) -> str:
    seconds = max(int(seconds), 0)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _fmt_sol(value: float) -> str:
    return f"{value:+.4f}"


def _sparkline(values: list[float], width: int = 24) -> Text:
    """Render a cumulative-PnL series as a block sparkline, colored by sign."""
    blocks = "▁▂▃▄▅▆▇█"
    if len(values) < 2:  # noqa: PLR2004
        return Text("no equity yet", style="dim italic")
    series = values[-width:]
    lo, hi = min(series), max(series)
    span = (hi - lo) or 1.0
    line = Text(no_wrap=True, overflow="ellipsis")
    for value in series:
        idx = int((value - lo) / span * (len(blocks) - 1))
        line.append(blocks[idx] + " ", style="green" if value >= 0 else "red")
    return line


class Dashboard:
    """Tail the newest bot log and render one frame at a time."""

    def __init__(self) -> None:
        self.bot_name, self.strategy = _detect_active_bot()
        self.positions_file = REPO_ROOT / "positions" / f"{self.bot_name}.json"
        self.log_glob = f"{self.bot_name}_*.log"
        self.path: Path | None = None
        self.offset = 0
        self.viewer_started = time.time()
        self.run_started: datetime | None = None
        self.feed: deque[tuple[str, str, str]] = deque(maxlen=FEED_LINES)
        self.symbols: dict[str, str] = {}
        self.balance: float | None = None
        self.proven = 0
        self.sources = (0, 0, 0, 0)
        self.counters = {"new": 0, "first": 0, "proven": 0, "copies": 0, "errors": 0}
        self.run_pnl = 0.0
        self.run_wins = 0
        self.run_losses = 0
        self.trades: list[dict] = []
        self.total_pnl = 0.0
        self.closed = 0
        self.wins = 0
        self.losses = 0
        self.win_rate = 0.0
        self.profit_factor = 0.0
        self.best_pnl = 0.0
        self.worst_pnl = 0.0
        self.avg_pnl = 0.0
        self.equity: list[float] = []
        self.positions: list[dict] = []
        self.trades_mtime = 0.0
        self.positions_mtime = 0.0
        self.last_line_at = 0.0
        # Paper vs real, from the environment first; the log's "DRY RUN mode"
        # line overrides it once seen. None means unknown (show "--").
        env_paper = os.environ.get("PUMPBOT_DRY_RUN", "").lower() in (
            "1",
            "true",
            "yes",
        )
        self.paper: bool | None = env_paper
        self.config = self._load_config()

    def _load_config(self) -> dict:
        """Active exit params, read from the bot YAML (best-effort)."""
        path = REPO_ROOT / "bots" / f"{self.bot_name}.yaml"
        try:
            import yaml  # noqa: PLC0415

            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, ValueError, ImportError):
            return {}
        trade = data.get("trade", {})
        sm = data.get("smart_money", {})
        return {
            "tp": trade.get("take_profit_percentage"),
            "sl": trade.get("stop_loss_percentage"),
            "hold": trade.get("max_hold_time"),
            "trail": trade.get("trailing_stop_percentage"),
            "open": trade.get("max_open_positions"),
            "liq": sm.get("min_liquidity_sol"),
            "score": sm.get("min_score"),
            "rug": sm.get("rugcheck_max_score"),
        }

    # ---------------------------------------------------------------- input

    def _newest_log(self) -> Path | None:
        files = list(LOG_DIR.glob(self.log_glob))
        if not files:
            return None
        return max(files, key=lambda item: item.stat().st_mtime)

    def _reset_run(self) -> None:
        self.offset = 0
        self.run_started = None
        self.feed.clear()
        self.symbols.clear()
        self.run_pnl = 0.0
        self.run_wins = 0
        self.run_losses = 0
        self.counters = {"new": 0, "first": 0, "proven": 0, "copies": 0, "errors": 0}

    def _add(self, kind: str, text: str, stamp: str) -> None:
        self.feed.append((stamp[11:19], kind, text))

    def poll_log(self) -> None:
        newest = self._newest_log()
        if newest is None:
            return
        if newest != self.path:
            self.path = newest
            self._reset_run()
            self._add("info", f"attached to {newest.name}", time.strftime("%H:%M:%S"))
        try:
            size = newest.stat().st_size
            if size < self.offset:
                self.offset = 0
            with newest.open("r", encoding="utf-8", errors="replace") as handle:
                handle.seek(self.offset)
                lines = handle.readlines()
                self.offset = handle.tell()
        except OSError:
            return
        for raw in lines:
            self._handle_line(raw.rstrip("\r\n"))

    def _handle_line(self, line: str) -> None:  # noqa: C901, PLR0911, PLR0912, PLR0915
        match = LINE_RE.match(line)
        if match is None:
            return
        stamp, _logger, level, message = match.groups()
        self.last_line_at = time.time()
        if PAPER_RE.search(message):
            self.paper = True
        if self.run_started is None:
            try:
                self.run_started = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                self.run_started = None

        if level == "ERROR":
            self.counters["errors"] += 1
            self._add("error", message[:110], stamp)
            return

        if (found := U_NEW_RE.search(message)) is not None:
            symbol, _short, mint = found.groups()
            self.symbols[mint] = symbol
            self.counters["new"] += 1
            self._add("new", f"{symbol}  {mint[:8]}", stamp)
            return

        if (found := U_BUY_RE.search(message)) is not None:
            self.counters["copies"] += 1
            self._add("buy", f"{found.group(1)}  bought", stamp)
            return

        if (found := U_POS_RE.search(message)) is not None:
            self._add("buy", f"{found.group(1)}  position open", stamp)
            return

        if (found := U_TPSL_RE.search(message)) is not None:
            self._add("info", f"{found.group(1)}: {found.group(2)} SOL", stamp)
            return

        if (found := NEW_TOKEN_RE.search(message)) is not None:
            symbol, mint = found.groups()
            self.symbols[mint] = symbol
            self.counters["new"] += 1
            self._add("new", f"{symbol}  {mint}", stamp)
            return

        if (found := FIRST_BUY_RE.search(message)) is not None:
            mint, wallet, proven = found.groups()
            self.counters["first"] += 1
            if proven == "True":
                self.counters["proven"] += 1
                symbol = self.symbols.get(mint, mint)
                self._add("proven", f"{symbol}  {wallet} bought", stamp)
            return

        if (found := COPYING_RE.search(message)) is not None:
            mint, amount = found.groups()
            symbol = self.symbols.get(mint, mint)
            self._add("copy", f"{symbol}  {amount} SOL copy", stamp)
            return

        if (found := COPY_OK_RE.search(message)) is not None:
            self.counters["copies"] += 1
            self._add("buy", f"{found.group(1)}  buy confirmed", stamp)
            return

        if (found := COPY_FAIL_RE.search(message)) is not None:
            self._add("fail", f"{found.group(1)}  {found.group(2)[:90]}", stamp)
            return

        if (found := SKIP_RE.search(message)) is not None:
            self._add("skip", f"{found.group(1)}  {found.group(2)[:90]}", stamp)
            return

        if (found := EXIT_RE.search(message)) is not None:
            symbol, reason = found.groups()
            self._add("exit", f"{symbol or 'position'}  {reason}", stamp)
            return

        if (found := FINAL_PNL_RE.search(message)) is not None:
            percent, pnl = float(found.group(1)), float(found.group(2))
            self.run_pnl += pnl
            if pnl >= 0:
                self.run_wins += 1
                self._add("win", f"closed  {percent:+.1f}%  {_fmt_sol(pnl)} SOL", stamp)
            else:
                self.run_losses += 1
                self._add(
                    "loss", f"closed  {percent:+.1f}%  {_fmt_sol(pnl)} SOL", stamp
                )
            return

        if (found := BALANCE_RE.search(message)) is not None:
            self.balance = float(found.group(1))
            self._add("info", f"wallet balance {self.balance:.4f} SOL", stamp)
            return

        if (found := SOURCES_RE.search(message)) is not None:
            self.sources = tuple(int(value) for value in found.groups())
            self._add("info", f"wallets active {self.sources[3]}", stamp)
            return

        if "Proven wallets:" in message:
            try:
                self.proven = int(message.rsplit(":", 1)[1])
            except ValueError:
                pass

    def poll_trades(self) -> None:
        if not TRADES_FILE.exists():
            return
        mtime = TRADES_FILE.stat().st_mtime
        if mtime == self.trades_mtime:
            return
        self.trades_mtime = mtime
        try:
            lines = TRADES_FILE.read_text(
                encoding="utf-8", errors="replace"
            ).splitlines()
        except OSError:
            return
        mine: list[dict] = []
        every: list[dict] = []
        for line in lines:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if row.get("action") == "sell" and row.get("pnl") is not None:
                every.append(row)
                if row.get("bot") == self.bot_name:
                    mine.append(row)
        # The active bot may have no closed trades yet (fresh name, or dry-run
        # with no copy). Fall back to every bot's history so the panel is not
        # empty; the active bot's own rows win once it has any.
        rows = mine or every
        self.trades = rows[-8:]
        self.total_pnl = sum(float(row["pnl"]) for row in rows)
        pnls = [float(row["pnl"]) for row in rows]
        self.closed = len(pnls)
        self.wins = sum(1 for p in pnls if p > 0)
        self.losses = self.closed - self.wins
        self.win_rate = (self.wins / self.closed * 100) if self.closed else 0.0
        gross_win = sum(p for p in pnls if p > 0)
        gross_loss = abs(sum(p for p in pnls if p < 0))
        self.profit_factor = (
            (gross_win / gross_loss)
            if gross_loss
            else (float("inf") if gross_win else 0.0)
        )
        self.best_pnl = max(pnls) if pnls else 0.0
        self.worst_pnl = min(pnls) if pnls else 0.0
        self.avg_pnl = (self.total_pnl / self.closed) if self.closed else 0.0
        running = 0.0
        self.equity = []
        for p in pnls[-40:]:
            running += p
            self.equity.append(running)

    def poll_positions(self) -> None:
        if not self.positions_file.exists():
            self.positions = []
            return
        mtime = self.positions_file.stat().st_mtime
        if mtime == self.positions_mtime:
            return
        self.positions_mtime = mtime
        try:
            data = json.loads(self.positions_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        self.positions = data.get("positions", [])

    def poll(self) -> None:
        self.poll_log()
        self.poll_trades()
        self.poll_positions()

    # --------------------------------------------------------------- render

    def _alive(self) -> bool:
        return self.last_line_at > 0 and (
            time.time() - self.last_line_at < ALIVE_WINDOW_SECONDS
        )

    def _header(self) -> Panel:
        alive = self._alive()
        status = (
            Text("● LIVE", style="bold green")
            if alive
            else Text("● STALE", style="bold red")
        )
        uptime = (
            _fmt_duration((datetime.now() - self.run_started).total_seconds())
            if self.run_started
            else "--:--:--"
        )
        label = "COPY" if self.strategy == "smart_money_copy" else "SNIPER"
        mode = (
            Text("PAPER", style="bold yellow")
            if self.paper
            else Text("REAL", style="bold red")
            if self.paper is False
            else Text("----", style="dim")
        )
        title = Text.assemble(
            ("PUMP.FUN  ", "bold white"),
            (label, "bold cyan"),
            ("  ", ""),
            mode,
            ("     ", ""),
            status,
            (f"   run {uptime}", "dim"),
        )
        stats = Table.grid(expand=True)
        for _ in range(5):
            stats.add_column(justify="center")
        balance = f"{self.balance:.4f} SOL" if self.balance is not None else "--"
        pnl_style = "bold green" if self.run_pnl >= 0 else "bold red"
        total_style = "bold green" if self.total_pnl >= 0 else "bold red"
        stats.add_row(
            Text.assemble(("BALANCE ", "dim"), (balance, "bold white")),
            Text.assemble(("OPEN ", "dim"), (str(len(self.positions)), "bold white")),
            Text.assemble(
                ("RUN PnL ", "dim"), (_fmt_sol(self.run_pnl) + " SOL", pnl_style)
            ),
            Text.assemble(
                ("TOTAL ", "dim"), (_fmt_sol(self.total_pnl) + " SOL", total_style)
            ),
            Text.assemble(
                ("WINRATE ", "dim"),
                (f"{self.win_rate:.0f}%", "bold white"),
                (f"  {self.wins}W/{self.losses}L", "dim"),
            ),
        )
        return Panel(
            Group(Align.center(title), stats),
            border_style="cyan",
            padding=(0, 1),
        )

    def _feed_panel(self) -> Panel:
        rows: list[Text] = []
        for stamp, kind, text in self.feed:
            style, icon = KIND_STYLE.get(kind, ("white", "•"))
            line = Text(no_wrap=True, overflow="ellipsis")
            line.append(f"{stamp}  ", style="dim")
            line.append(f"{icon} ", style=style)
            line.append(
                text, style=style if kind in ("proven", "buy", "fail") else "white"
            )
            rows.append(line)
        body = (
            Group(*rows)
            if rows
            else Text("waiting for launches ...", style="dim italic")
        )
        title = f"[bold cyan]LIVE LAUNCHES[/] [dim]{time.strftime('%H:%M:%S')}[/]"
        return Panel(body, title=title, border_style="cyan", padding=(0, 1))

    def _trades_panel(self) -> Panel:
        table = Table.grid(expand=True, padding=(0, 1))
        table.add_column(width=5)
        table.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
        table.add_column(justify="right", width=10)
        table.add_column(justify="right", width=8)
        for row in reversed(self.trades):
            pnl = float(row.get("pnl", 0.0))
            pct = float(row.get("pnl_pct", 0.0))
            style = "green" if pnl >= 0 else "red"
            stamp = str(row.get("timestamp", ""))
            try:
                clock = (
                    datetime.fromisoformat(stamp)
                    .replace(tzinfo=UTC)
                    .astimezone()
                    .strftime("%H:%M")
                )
            except ValueError:
                clock = stamp[11:16]
            mint = str(row.get("token_address", ""))
            symbol = str(row.get("symbol") or "").strip()
            if not symbol:
                symbol = self.symbols.get(mint[:8]) or f"{mint[:6]}..."
            table.add_row(
                clock,
                symbol[:18],
                _fmt_sol(pnl),
                f"{pct:+.0f}%",
                style=style,
            )
        if not self.trades:
            body: object = Text("no closed trades yet", style="dim italic")
        else:
            body = table
        title = (
            f"[bold magenta]TRADES[/] [dim]total[/] "
            f"[{'green' if self.total_pnl >= 0 else 'red'}]{_fmt_sol(self.total_pnl)} SOL[/]"
        )
        return Panel(body, title=title, border_style="magenta", padding=(0, 1))

    def _positions_panel(self) -> Panel:
        if not self.positions:
            body: object = Text("flat", style="dim italic")
        else:
            table = Table.grid(expand=True, padding=(0, 1))
            table.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
            table.add_column(justify="right", width=9)
            table.add_column(justify="right", width=9)
            table.add_column(justify="right", width=7)
            now = datetime.now()
            for position in self.positions[:4]:
                symbol = (
                    str(position.get("symbol") or "")
                    or str(position.get("mint", ""))[:6]
                )
                entry = float(position.get("buy", {}).get("price") or 0.0)
                amount = float(position.get("buy", {}).get("amount") or 0.0)
                hold = "--"
                stamp = position.get("entry_time")
                if isinstance(stamp, str) and stamp:
                    try:
                        held = (now - datetime.fromisoformat(stamp)).total_seconds()
                        hold = _fmt_duration(held)[:5]
                    except ValueError:
                        hold = "--"
                table.add_row(symbol[:16], f"{entry:.2e}", f"{amount:.0f}", hold)
            body = table
        title = f"[bold yellow]OPEN POSITIONS[/] [dim]{len(self.positions)}[/]"
        return Panel(body, title=title, border_style="yellow", padding=(0, 1))

    def _session_panel(self) -> Panel:
        pf = self.profit_factor
        pf_s = "inf" if pf == float("inf") else f"{pf:.2f}"
        grid = Table.grid(expand=True, padding=(0, 1))
        grid.add_column(justify="right", width=9)
        grid.add_column(justify="right", width=9)
        grid.add_column(justify="right", width=9)
        grid.add_row(
            Text.assemble(("CLOSED ", "dim"), (str(self.closed), "bold white")),
            Text.assemble(("WIN% ", "dim"), (f"{self.win_rate:.0f}", "bold white")),
            Text.assemble(("PF ", "dim"), (pf_s, "bold white")),
        )
        grid.add_row(
            Text.assemble(("BEST ", "dim"), (_fmt_sol(self.best_pnl), "green")),
            Text.assemble(("WORST ", "dim"), (_fmt_sol(self.worst_pnl), "red")),
            Text.assemble(("AVG ", "dim"), (_fmt_sol(self.avg_pnl), "white")),
        )
        body: object = Group(grid, _sparkline(self.equity))
        title = (
            f"[bold green]SESSION[/] [dim]total[/] "
            f"[{'green' if self.total_pnl >= 0 else 'red'}]{_fmt_sol(self.total_pnl)} SOL[/]"
        )
        return Panel(body, title=title, border_style="green", padding=(0, 1))

    def _footer(self) -> Panel:
        api, file_wallets, history, active = self.sources
        wallets = Text.assemble(
            ("WALLETS ", "dim"),
            (str(active or self.proven), "bold white"),
            (f"   api {api} · file {file_wallets} · history {history}", "dim"),
        )
        counters = Text.assemble(
            ("LAUNCHES ", "dim"),
            (f"{self.counters['new']:,}", "bold white"),
            ("   BUYS ", "dim"),
            (f"{self.counters['first']:,}", "bold white"),
            ("   SMART ", "dim"),
            (str(self.counters["proven"]), "bold green"),
            ("   ERRORS ", "dim"),
            (
                str(self.counters["errors"]),
                "bold red" if self.counters["errors"] else "dim",
            ),
            ("   VIEWER ", "dim"),
            (_fmt_duration(time.time() - self.viewer_started), "dim"),
        )
        cfg = self.config
        if cfg:
            op = cfg.get("open")
            op_s = "∞" if op in (None, 0) else str(op)
            config = Text.assemble(
                ("CONFIG ", "dim"),
                (
                    f"TP {cfg.get('tp')}  SL {cfg.get('sl')}  hold {cfg.get('hold')}s"
                    f"  trail {cfg.get('trail')}  max_open {op_s}"
                    f"  liq {cfg.get('liq')}  score {cfg.get('score')}"
                    f"  rug {cfg.get('rug')}",
                    "dim",
                ),
            )
            return Panel(
                Group(
                    Align.center(wallets), Align.center(counters), Align.center(config)
                ),
                border_style="bright_black",
                padding=(0, 1),
            )
        return Panel(
            Group(Align.center(wallets), Align.center(counters)),
            border_style="bright_black",
            padding=(0, 1),
        )

    def render(self, width: int | None = None) -> Layout:
        layout = Layout()
        layout.split_column(
            Layout(self._header(), name="header", size=4),
            Layout(name="body", ratio=1),
            Layout(self._footer(), name="footer", size=6),
        )
        narrow = width is not None and width < NARROW_WIDTH
        if narrow:
            layout["body"].split_column(
                Layout(self._feed_panel(), name="feed", ratio=3),
                Layout(self._session_panel(), name="session", ratio=2),
                Layout(self._trades_panel(), name="trades", ratio=2),
            )
        else:
            layout["body"].split_row(
                Layout(self._feed_panel(), name="feed", ratio=3),
                Layout(name="side", ratio=2),
            )
            layout["side"].split_column(
                Layout(self._session_panel(), name="session", ratio=2),
                Layout(self._trades_panel(), name="trades", ratio=2),
                Layout(self._positions_panel(), name="positions", ratio=2),
            )
        return layout


def main() -> int:
    parser = argparse.ArgumentParser(description="Live dashboard for the copy bot")
    parser.add_argument(
        "--once",
        action="store_true",
        help="render one frame to stdout and exit (no full-screen mode)",
    )
    parser.add_argument(
        "--no-screen",
        action="store_true",
        help="keep the terminal scrollback instead of using the alternate screen",
    )
    args = parser.parse_args()

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    console = Console(legacy_windows=False)
    dashboard = Dashboard()
    dashboard.poll()

    if args.once:
        console.print(dashboard.render(console.size.width))
        return 0

    try:
        with Live(
            dashboard.render(console.size.width),
            console=console,
            screen=not args.no_screen,
            refresh_per_second=4,
            transient=False,
        ) as live:
            while True:
                dashboard.poll()
                live.update(dashboard.render(console.size.width))
                time.sleep(POLL_SECONDS)
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
