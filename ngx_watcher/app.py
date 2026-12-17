"""Composition root - the one place that knows about every part and wires
them together.

Run model (GitHub Actions batch): every invocation is one short-lived
process that does its work and exits. Modes:
  poll   - drain Telegram commands, poll market + news, send real-time alerts
  digest - drain commands, send the end-of-day digest
  once   - poll + digest to the console (local smoke test; no Telegram)
Cadence lives in .github/workflows/watch.yml, not in code.
"""

from __future__ import annotations

import logging
from datetime import date

import httpx

from ngx_watcher.alerts.engine import AlertEngine
from ngx_watcher.config import Settings
from ngx_watcher.engines import dividends as div_engine
from ngx_watcher.engines import fundamentals as fund_engine
from ngx_watcher.engines import technical as tech_engine
from ngx_watcher.engines.news import NewsWatcher
from ngx_watcher.ingestion.ngn_market import NGNMarketClient
from ngx_watcher.ingestion.mock import MockClient
from ngx_watcher.models import Signal
from ngx_watcher.notify import ConsoleNotifier, TelegramNotifier
from ngx_watcher.seed import NEWS_ALIASES, NGX30_SEED
from ngx_watcher.storage.db import connect, init_db
from ngx_watcher.storage.repos import (AlertRepo, DividendRepo,
                                       FundamentalsRepo, NewsRepo, PriceRepo,
                                       SettingsRepo, WatchlistRepo)
from ngx_watcher.util import now_utc_iso, today_lagos

log = logging.getLogger(__name__)


class App:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

        self.db = connect(settings)
        init_db(self.db)
        self.watchlist = WatchlistRepo(self.db)
        self.prices = PriceRepo(self.db)
        self.dividends = DividendRepo(self.db)
        self.fundamentals = FundamentalsRepo(self.db)
        self.news = NewsRepo(self.db)
        self.alert_repo = AlertRepo(self.db)
        self.settings_repo = SettingsRepo(self.db)

        if self.watchlist.seed_if_empty(NGX30_SEED):
            log.info("First run: watchlist seeded with %d NGX 30 names",
                     len(NGX30_SEED))

        if settings.mock_mode:
            self.client = MockClient(NGX30_SEED)
            log.warning("MOCK MODE - synthetic market data (no NGN_MARKET_API_KEY "
                        "set, or USE_MOCK_DATA=true)")
        else:
            self.client = NGNMarketClient(settings, budget_store=self.settings_repo)

        self.news_http = httpx.AsyncClient(
            timeout=settings.http_timeout_seconds,
            headers={"User-Agent": "ngx-watcher/0.1 (personal alert bot)"},
        )
        self.notifier = ConsoleNotifier()
        self.alert_engine = AlertEngine(self.alert_repo, self.dividends,
                                        self.prices, self.settings_repo,
                                        self.notifier)

    def today(self) -> date:
        return today_lagos()

    # --- alias map for news matching (rebuilt per run so /watchlist add
    # affects headline matching immediately) ------------------------------
    def _news_aliases(self) -> dict[str, list[str]]:
        aliases: dict[str, list[str]] = {}
        for sym, name in self.watchlist.names().items():
            phrases = [name.lower()] if name else []
            phrases += [p for p in NEWS_ALIASES.get(sym, []) if p not in phrases]
            aliases[sym] = phrases
        return aliases

    # --- one-time backfill -------------------------------------------------
    async def maybe_backfill(self) -> None:
        """Technical indicators need ~50 bars. Mock mode fabricates them; on
        the live free tier the history endpoint is gated, so we probe once
        and otherwise let history accumulate from the daily polls."""
        symbols = self.watchlist.symbols()
        if not symbols or self.prices.bar_count(symbols[0]) >= 60:
            return
        filled = 0
        for sym in symbols:
            bars = await self.client.get_history(sym, 130)
            if not bars:
                break  # endpoint unavailable - no point asking 29 more times
            for b in bars:
                self.prices.upsert_bar(b.symbol, b.day, b.open, b.high,
                                       b.low, b.close, b.volume)
            filled += 1
        self.prices.commit()
        if filled:
            log.info("Backfilled daily history for %d symbols", filled)

    # --- work units ---------------------------------------------------------
    async def poll_market(self) -> None:
        try:
            await self._poll_market()
        except Exception:
            log.exception("Market poll failed")

    async def _poll_market(self) -> None:
        today = self.today()
        signals: list[Signal] = []

        quotes = await self.client.get_all_quotes()
        if quotes:
            for q in quotes:
                self.watchlist.upsert_meta(q.symbol, q.name, q.sector)
                if q.price:
                    # Store ALL NGX symbols, not just the watchlist - it is
                    # ~3 MB/year and means a stock added later already has
                    # history for its indicators.
                    self.prices.upsert_bar(q.symbol, today, q.open, q.high,
                                           q.low, q.price, q.volume)
            self.prices.commit()
            self.settings_repo.set("last_market_poll", now_utc_iso())
            log.info("Market poll: %d quotes stored for %s", len(quotes), today)
        else:
            log.warning("Market poll returned no quotes (budget, outage, or "
                        "shape mismatch) - engines will run on stored data")

        # Dividends: the free NGN Market plan has no structured dividend
        # endpoint; rows still arrive via /div add and the news watcher.
        for event in await self.client.get_dividends():
            if self.dividends.add(event):
                signals.append(div_engine.new_declaration_signal(
                    event.symbol, event.amount, event.ex_date.isoformat(),
                    event.source))

        watch_symbols = self.watchlist.symbols()
        th = self.settings_repo.thresholds()

        # Fundamentals: refresh only stale snapshots, capped per run, so
        # this never eats the daily API budget.
        stale = self.fundamentals.stale_symbols(
            watch_symbols, self.settings.fundamentals_max_age_days, today)
        for sym in stale[:self.settings.fundamentals_requests_per_cycle]:
            fresh = await self.client.get_fundamentals(sym)
            if fresh:
                self.fundamentals.upsert(fresh, today)

        # --- run the rule engines on stored data ---
        for sym in watch_symbols:
            df = self.prices.history_df(sym)
            if not df.empty:
                signals.extend(tech_engine.evaluate(sym, df, th))

        upcoming = self.dividends.upcoming(today, int(th["div_lookahead_days"]))
        closes = {r["symbol"]: self.prices.latest_close(r["symbol"])
                  for r in upcoming}
        signals.extend(div_engine.evaluate(today, upcoming, closes, th))

        snapshots = self.fundamentals.latest_for(watch_symbols)
        signals.extend(fund_engine.evaluate(today, snapshots, th))

        await self.alert_engine.process(signals)

    async def poll_news(self) -> None:
        try:
            watcher = NewsWatcher(self.news_http, self.news, self._news_aliases())
            th = self.settings_repo.thresholds()
            signals = await watcher.run(float(th["news_dup_jaccard"]))
            self.settings_repo.set("last_news_poll", now_utc_iso())
            log.info("News poll: %d relevant new item(s)", len(signals))
            await self.alert_engine.process(signals)
        except Exception:
            log.exception("News poll failed")

    async def send_digest(self) -> None:
        try:
            await self.alert_engine.send_digest(self.today())
        except Exception:
            log.exception("Digest failed")

    # --- run modes ------------------------------------------------------------
    async def run(self, mode: str) -> None:
        """One batch invocation. `mode`: poll | digest | once."""
        bot = None
        try:
            if mode != "once" and self.settings.telegram_bot_token:
                from telegram import Bot
                bot = Bot(self.settings.telegram_bot_token)
                await bot.initialize()
                self.notifier = TelegramNotifier(
                    bot,
                    lambda: (self.settings.telegram_chat_id
                             or self.settings_repo.get("owner_chat_id")),
                )
                self.alert_engine.notifier = self.notifier

                from ngx_watcher.telegram_bot import CommandProcessor
                await CommandProcessor(self, bot).drain()
            elif mode != "once":
                log.warning("No TELEGRAM_BOT_TOKEN - alerts print to the console")

            if mode in ("poll", "once"):
                await self.maybe_backfill()
                await self.poll_market()
                await self.poll_news()
            if mode in ("digest", "once"):
                await self.send_digest()
        finally:
            if bot:
                await bot.shutdown()
            await self.close()

    async def close(self) -> None:
        await self.client.close()
        await self.news_http.aclose()
        self.db.sync()  # best-effort final pull; writes were already forwarded
        self.db.close()
