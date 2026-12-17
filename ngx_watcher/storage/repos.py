"""Repositories - one small class per table, owning that table's SQL.

The rest of the app never writes SQL; it calls these methods. Each class
takes the driver-agnostic `Db` adapter, so the same code runs against Turso
in production and a local SQLite file in dev/tests. Rows are plain dicts.
"""

from __future__ import annotations

import json
from datetime import date, timedelta

import pandas as pd

from ngx_watcher.models import DividendEvent, Fundamentals, NewsItem, Signal
from ngx_watcher.seed import DEFAULT_THRESHOLDS
from ngx_watcher.storage.db import Db
from ngx_watcher.util import now_utc_iso


class WatchlistRepo:
    def __init__(self, db: Db) -> None:
        self.db = db

    def symbols(self) -> list[str]:
        rows = self.db.query(
            "SELECT symbol FROM stocks WHERE in_watchlist = 1 ORDER BY symbol")
        return [r["symbol"] for r in rows]

    def names(self) -> dict[str, str]:
        rows = self.db.query(
            "SELECT symbol, name FROM stocks WHERE in_watchlist = 1")
        return {r["symbol"]: r["name"] or r["symbol"] for r in rows}

    def add(self, symbol: str, name: str | None = None,
            sector: str | None = None) -> None:
        symbol = symbol.strip().upper()
        self.db.execute(
            """INSERT INTO stocks (symbol, name, sector, in_watchlist, added_at)
               VALUES (?, ?, ?, 1, ?)
               ON CONFLICT(symbol) DO UPDATE SET
                 in_watchlist = 1,
                 name = COALESCE(excluded.name, stocks.name),
                 sector = COALESCE(excluded.sector, stocks.sector)""",
            (symbol, name, sector, now_utc_iso()))
        self.db.commit()

    def remove(self, symbol: str) -> bool:
        self.db.execute(
            "UPDATE stocks SET in_watchlist = 0 WHERE symbol = ? AND in_watchlist = 1",
            (symbol.strip().upper(),))
        changed = self.db.changes() > 0
        self.db.commit()
        return changed

    def upsert_meta(self, symbol: str, name: str | None, sector: str | None) -> None:
        """Record a symbol seen in the market feed without touching its
        watchlist flag."""
        self.db.execute(
            """INSERT INTO stocks (symbol, name, sector, in_watchlist, added_at)
               VALUES (?, ?, ?, 0, ?)
               ON CONFLICT(symbol) DO UPDATE SET
                 name = COALESCE(excluded.name, stocks.name),
                 sector = COALESCE(excluded.sector, stocks.sector)""",
            (symbol, name, sector, now_utc_iso()))

    def seed_if_empty(self, seed_rows: list[tuple[str, str, str]]) -> bool:
        row = self.db.query_one(
            "SELECT COUNT(*) AS n FROM stocks WHERE in_watchlist = 1")
        if row and row["n"]:
            return False
        for symbol, name, sector in seed_rows:
            self.add(symbol, name, sector)
        return True


class PriceRepo:
    def __init__(self, db: Db) -> None:
        self.db = db

    def upsert_bar(self, symbol: str, day: date, open_: float | None,
                   high: float | None, low: float | None,
                   close: float, volume: float | None) -> None:
        self.db.execute(
            """INSERT OR REPLACE INTO price_history
               (symbol, day, open, high, low, close, volume)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (symbol, day.isoformat(), open_, high, low, close, volume))

    def commit(self) -> None:
        self.db.commit()

    def history_df(self, symbol: str, limit_days: int = 250) -> pd.DataFrame:
        """Daily bars as a DataFrame, oldest first, indexed by day string -
        the shape the technical engine's rolling-window math expects."""
        rows = self.db.query(
            """SELECT day, open, high, low, close, volume FROM price_history
               WHERE symbol = ? ORDER BY day DESC LIMIT ?""",
            (symbol, limit_days))
        if not rows:
            return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
        return pd.DataFrame(rows).set_index("day").sort_index()

    def latest_close(self, symbol: str) -> float | None:
        row = self.db.query_one(
            "SELECT close FROM price_history WHERE symbol = ? ORDER BY day DESC LIMIT 1",
            (symbol,))
        return row["close"] if row else None

    def bar_count(self, symbol: str) -> int:
        row = self.db.query_one(
            "SELECT COUNT(*) AS n FROM price_history WHERE symbol = ?", (symbol,))
        return row["n"] if row else 0

    def total_rows(self) -> int:
        row = self.db.query_one("SELECT COUNT(*) AS n FROM price_history")
        return row["n"] if row else 0


class DividendRepo:
    def __init__(self, db: Db) -> None:
        self.db = db

    def add(self, event: DividendEvent) -> bool:
        """Insert if new. Returns True only for genuinely new rows, which is
        what lets the caller raise a 'new dividend declared' signal exactly
        once per declaration."""
        self.db.execute(
            """INSERT OR IGNORE INTO dividends
               (symbol, amount, currency, ex_date, payment_date, source, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (event.symbol, event.amount, event.currency, event.ex_date.isoformat(),
             event.payment_date.isoformat() if event.payment_date else None,
             event.source, now_utc_iso()))
        inserted = self.db.changes() > 0
        self.db.commit()
        return inserted

    def upcoming(self, today: date, within_days: int) -> list[dict]:
        end = today + timedelta(days=within_days)
        return self.db.query(
            """SELECT * FROM dividends WHERE ex_date >= ? AND ex_date <= ?
               ORDER BY ex_date""",
            (today.isoformat(), end.isoformat()))


class FundamentalsRepo:
    def __init__(self, db: Db) -> None:
        self.db = db

    def upsert(self, f: Fundamentals, as_of: date) -> None:
        self.db.execute(
            """INSERT OR REPLACE INTO fundamentals
               (symbol, as_of, pe, eps, dividend_yield, market_cap, sector, raw_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (f.symbol, as_of.isoformat(), f.pe, f.eps, f.dividend_yield,
             f.market_cap, f.sector, f.model_dump_json()))
        self.db.commit()

    def latest_for(self, symbols: list[str]) -> dict[str, dict]:
        """Most recent snapshot per symbol. The correlated subquery picks the
        newest as_of within each symbol's group."""
        if not symbols:
            return {}
        marks = ",".join("?" for _ in symbols)
        rows = self.db.query(
            f"""SELECT f.* FROM fundamentals f
                WHERE f.symbol IN ({marks})
                  AND f.as_of = (SELECT MAX(as_of) FROM fundamentals
                                 WHERE symbol = f.symbol)""",
            symbols)
        return {r["symbol"]: r for r in rows}

    def stale_symbols(self, symbols: list[str], max_age_days: int,
                      today: date) -> list[str]:
        latest = self.latest_for(symbols)
        cutoff = (today - timedelta(days=max_age_days)).isoformat()
        return [s for s in symbols
                if s not in latest or latest[s]["as_of"] < cutoff]


class NewsRepo:
    def __init__(self, db: Db) -> None:
        self.db = db

    def link_exists(self, link: str) -> bool:
        return self.db.query_one(
            "SELECT 1 AS x FROM news_items WHERE link = ?", (link,)) is not None

    def recent_token_sets(self, days: int = 3) -> list[set[str]]:
        cutoff = (date.today() - timedelta(days=days)).isoformat()
        rows = self.db.query(
            "SELECT title_tokens FROM news_items WHERE first_seen_at >= ?",
            (cutoff,))
        return [set(r["title_tokens"].split()) for r in rows if r["title_tokens"]]

    def add(self, item: NewsItem, tokens: set[str], matched: str) -> None:
        self.db.execute(
            """INSERT OR IGNORE INTO news_items
               (link, title, source, published_at, title_tokens, matched, first_seen_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (item.link, item.title, item.source,
             item.published_at.isoformat() if item.published_at else None,
             " ".join(sorted(tokens)), matched, now_utc_iso()))
        self.db.commit()

    def recent(self, limit: int = 5) -> list[dict]:
        return self.db.query(
            "SELECT * FROM news_items ORDER BY first_seen_at DESC LIMIT ?",
            (limit,))


class AlertRepo:
    def __init__(self, db: Db) -> None:
        self.db = db

    def try_insert(self, fingerprint: str, signal: Signal) -> bool:
        """The dedup gate. INSERT OR IGNORE + changes() tells us atomically
        whether this fingerprint was new (send it) or seen before (drop it)."""
        self.db.execute(
            """INSERT OR IGNORE INTO alerts
               (fingerprint, category, tier, symbol, headline, detail, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (fingerprint, signal.category, signal.tier, signal.symbol,
             signal.headline, signal.detail, now_utc_iso()))
        inserted = self.db.changes() > 0
        self.db.commit()
        return inserted

    def mark_sent(self, fingerprint: str) -> None:
        self.db.execute(
            "UPDATE alerts SET sent_at = ? WHERE fingerprint = ?",
            (now_utc_iso(), fingerprint))
        self.db.commit()

    def pending_digest(self) -> list[dict]:
        return self.db.query(
            """SELECT * FROM alerts WHERE tier = 'digest' AND sent_at IS NULL
               ORDER BY category, created_at""")

    def mark_ids_sent(self, ids: list[int]) -> None:
        if not ids:
            return
        marks = ",".join("?" for _ in ids)
        self.db.execute(
            f"UPDATE alerts SET sent_at = ? WHERE id IN ({marks})",
            [now_utc_iso(), *ids])
        self.db.commit()

    def counts(self) -> dict[str, int]:
        row = self.db.query_one(
            """SELECT COUNT(*) AS total,
                      SUM(CASE WHEN sent_at IS NULL THEN 1 ELSE 0 END) AS pending
               FROM alerts""")
        return {"total": row["total"], "pending": row["pending"] or 0}


class SettingsRepo:
    """Key/value store. Because it lives in Turso, values persist across
    ephemeral CI runners - the NGN Market daily budget counter, the Telegram
    update offset and the owner chat id all rely on that."""

    def __init__(self, db: Db) -> None:
        self.db = db

    def get(self, key: str, default: str | None = None) -> str | None:
        row = self.db.query_one(
            "SELECT value FROM app_settings WHERE key = ?", (key,))
        return row["value"] if row else default

    def set(self, key: str, value: str) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO app_settings (key, value) VALUES (?, ?)",
            (key, value))
        self.db.commit()

    # --- thresholds -------------------------------------------------------
    def thresholds(self) -> dict[str, float | int]:
        """Defaults overlaid with any user overrides stored as JSON."""
        merged = dict(DEFAULT_THRESHOLDS)
        raw = self.get("thresholds")
        if raw:
            try:
                stored = json.loads(raw)
                merged.update({k: v for k, v in stored.items() if k in merged})
            except json.JSONDecodeError:
                pass
        return merged

    def set_threshold(self, key: str, value: str) -> float | int:
        """Coerce `value` to the type of the default for `key`, persist it,
        and return the coerced value. Raises KeyError/ValueError on bad input
        - the Telegram handler turns those into a helpful reply."""
        default = DEFAULT_THRESHOLDS[key]  # KeyError -> unknown threshold
        coerced: float | int = int(value) if isinstance(default, int) else float(value)
        raw = self.get("thresholds")
        stored = {}
        if raw:
            try:
                stored = json.loads(raw)
            except json.JSONDecodeError:
                stored = {}
        stored[key] = coerced
        self.set("thresholds", json.dumps(stored))
        return coerced
