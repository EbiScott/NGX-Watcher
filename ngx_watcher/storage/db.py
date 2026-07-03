"""Storage backend: Turso (libSQL) in production, stdlib sqlite3 locally.

Driver selection: if TURSO_DATABASE_URL is set we connect through the
`libsql` package as an *embedded replica* - a real SQLite file on the runner
that syncs with the remote primary (reads are local and fast; writes are
forwarded to Turso). Without the URL we open a plain local sqlite3 file,
which is what tests, mock mode and offline dev use. Both speak the same SQL.

The `Db` adapter hides the two drivers' API differences behind a minimal
surface the repositories use:
- rows come back as plain dicts (libsql does not implement sqlite3's
  row_factory, so we build dicts from cursor.description ourselves);
- "did that write do anything?" is answered with SQLite's changes()
  function instead of cursor.rowcount (portable across both drivers);
- schema versioning is a schema_migrations table instead of PRAGMA
  user_version (PRAGMA semantics over a synced replica are not guaranteed).
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from typing import Any

from ngx_watcher.config import Settings
from ngx_watcher.util import now_utc_iso

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1

# Individual statements (no executescript - libsql does not promise it).
SCHEMA_STATEMENTS: tuple[str, ...] = (
    # Every NGX symbol we have ever seen. `in_watchlist` (not row deletion)
    # controls membership, so removing a stock keeps its accumulated history.
    """CREATE TABLE IF NOT EXISTS stocks (
        symbol       TEXT PRIMARY KEY,
        name         TEXT,
        sector       TEXT,
        in_watchlist INTEGER NOT NULL DEFAULT 0,
        added_at     TEXT
    )""",
    # One row per stock per trading day. The composite primary key makes
    # writes naturally idempotent: re-polling the same day is INSERT OR
    # REPLACE onto the same row, never a duplicate.
    """CREATE TABLE IF NOT EXISTS price_history (
        symbol TEXT NOT NULL,
        day    TEXT NOT NULL,
        open   REAL,
        high   REAL,
        low    REAL,
        close  REAL NOT NULL,
        volume REAL,
        PRIMARY KEY (symbol, day)
    ) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS dividends (
        id           INTEGER PRIMARY KEY,
        symbol       TEXT NOT NULL,
        amount       REAL NOT NULL,
        currency     TEXT NOT NULL DEFAULT 'NGN',
        ex_date      TEXT NOT NULL,
        payment_date TEXT,
        source       TEXT NOT NULL DEFAULT 'manual',
        created_at   TEXT,
        UNIQUE (symbol, ex_date, amount)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_dividends_ex_date ON dividends (ex_date)",
    """CREATE TABLE IF NOT EXISTS fundamentals (
        symbol         TEXT NOT NULL,
        as_of          TEXT NOT NULL,
        pe             REAL,
        eps            REAL,
        dividend_yield REAL,
        market_cap     REAL,
        sector         TEXT,
        raw_json       TEXT,
        PRIMARY KEY (symbol, as_of)
    ) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS news_items (
        id            INTEGER PRIMARY KEY,
        link          TEXT UNIQUE NOT NULL,
        title         TEXT NOT NULL,
        source        TEXT,
        published_at  TEXT,
        title_tokens  TEXT,
        matched       TEXT,
        first_seen_at TEXT
    )""",
    "CREATE INDEX IF NOT EXISTS idx_news_first_seen ON news_items (first_seen_at)",
    # The dedup ledger. UNIQUE(fingerprint) is the mechanism that guarantees
    # "never notify the same signal twice": inserting an already-seen
    # fingerprint is a no-op, and only a successful insert triggers delivery.
    """CREATE TABLE IF NOT EXISTS alerts (
        id          INTEGER PRIMARY KEY,
        fingerprint TEXT UNIQUE NOT NULL,
        category    TEXT NOT NULL,
        tier        TEXT NOT NULL,
        symbol      TEXT,
        headline    TEXT NOT NULL,
        detail      TEXT,
        created_at  TEXT,
        sent_at     TEXT
    )""",
    "CREATE INDEX IF NOT EXISTS idx_alerts_pending ON alerts (tier, sent_at)",
    # Free-form key/value store: threshold overrides, owner chat id, the
    # Telegram update offset, job timestamps, the API budget counter.
    """CREATE TABLE IF NOT EXISTS app_settings (
        key   TEXT PRIMARY KEY,
        value TEXT
    )""",
)


class Db:
    """Thin driver-agnostic adapter. `driver` is one of:
    'turso' (embedded replica), 'turso-remote' (no local file), 'sqlite'."""

    def __init__(self, raw: Any, driver: str) -> None:
        self.raw = raw
        self.driver = driver

    def execute(self, sql: str, params: tuple | list = ()) -> None:
        self.raw.execute(sql, tuple(params))

    def query(self, sql: str, params: tuple | list = ()) -> list[dict]:
        cur = self.raw.execute(sql, tuple(params))
        cols = [d[0] for d in cur.description] if cur.description else []
        return [dict(zip(cols, row)) for row in cur.fetchall()]

    def query_one(self, sql: str, params: tuple | list = ()) -> dict | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def changes(self) -> int:
        """Rows affected by the immediately preceding write on this
        connection - SQLite's changes() works on both drivers, unlike
        cursor.rowcount which libsql does not guarantee."""
        cur = self.raw.execute("SELECT changes()")
        row = cur.fetchone()
        return int(row[0]) if row else 0

    def commit(self) -> None:
        self.raw.commit()

    def sync(self) -> None:
        """Pull the latest state from the Turso primary into the embedded
        replica. No-op for plain sqlite. Never fatal: on a network blip we
        continue on the replica's last-known state."""
        if self.driver == "turso":
            try:
                self.raw.sync()
            except Exception as exc:
                log.warning("Turso sync failed (continuing on replica): %s", exc)

    def close(self) -> None:
        try:
            self.raw.close()
        except Exception:
            pass


def connect_local(path: Path) -> Db:
    """Plain local SQLite - dev, tests, mock mode."""
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = sqlite3.connect(str(path))
    raw.execute("PRAGMA journal_mode=WAL")
    return Db(raw, "sqlite")


def connect(settings: Settings) -> Db:
    if not settings.turso_database_url:
        return connect_local(settings.db_path)

    import libsql  # imported lazily so local dev never needs the package

    settings.turso_replica_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        raw = libsql.connect(
            str(settings.turso_replica_path),
            sync_url=settings.turso_database_url,
            auth_token=settings.turso_auth_token,
        )
        db = Db(raw, "turso")
        db.sync()
        log.info("Storage: Turso embedded replica (%s)", settings.turso_replica_path)
        return db
    except TypeError:
        # Signature drift between libsql releases: fall back to remote-only,
        # where every statement goes over the wire but the API is identical.
        raw = libsql.connect(
            database=settings.turso_database_url,
            auth_token=settings.turso_auth_token,
        )
        log.info("Storage: Turso remote-only connection")
        return Db(raw, "turso-remote")


def init_db(db: Db) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS schema_migrations (
        version INTEGER PRIMARY KEY, applied_at TEXT)""")
    row = db.query_one("SELECT MAX(version) AS v FROM schema_migrations")
    current = (row or {}).get("v") or 0
    if current < SCHEMA_VERSION:
        for stmt in SCHEMA_STATEMENTS:
            db.execute(stmt)
        db.execute("INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                   (SCHEMA_VERSION, now_utc_iso()))
    db.commit()
