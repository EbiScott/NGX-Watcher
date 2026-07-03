"""HTTP client for the Mansa Markets API.

Design constraints (free "Standard" tier, verified from their docs 2026-07):
- auth:   `Authorization: Bearer <key>`
- limits: 10 requests/minute, 100/day -> token bucket + persistent daily budget
- bulk:   GET /api/v1/markets/exchanges/NGX/stocks returns every NGX stock in
          ONE request, so a full market poll costs 1 request, not 30.
- historical OHLCV is Professional-tier; we probe once, then stop asking.
- the dividends endpoint is documented as "planned" - we call it defensively
  and treat any failure as "no data yet".

NOTE: response shapes were taken from Mansa's public docs, which only show
partial examples. Field aliases in models.py absorb naming drift, but the
first live run with a real key should be checked against DEBUG logs.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
from datetime import date
from typing import Any

import httpx

from ngx_watcher.config import Settings
from ngx_watcher.models import DividendEvent, Fundamentals, PriceBar, Quote
from ngx_watcher.util import today_lagos

log = logging.getLogger(__name__)

RETRYABLE_STATUS = {429, 500, 502, 503, 504}
MAX_ATTEMPTS = 4


class TokenBucket:
    """Classic token-bucket rate limiter: capacity N, refills at N/60 tokens
    per second. `acquire` waits just long enough - no request is ever dropped,
    only delayed."""

    def __init__(self, per_minute: int) -> None:
        self.capacity = float(per_minute)
        self.tokens = float(per_minute)
        self.refill_per_sec = per_minute / 60.0
        self.updated = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = time.monotonic()
                self.tokens = min(
                    self.capacity,
                    self.tokens + (now - self.updated) * self.refill_per_sec,
                )
                self.updated = now
                if self.tokens >= 1.0:
                    self.tokens -= 1.0
                    return
                await asyncio.sleep((1.0 - self.tokens) / self.refill_per_sec)


class DailyBudget:
    """Counts requests per Lagos calendar day against a hard ceiling, and
    persists the count through the provided store (the app_settings table) so
    a restart cannot silently reset the meter."""

    def __init__(self, limit: int, store: Any | None = None) -> None:
        self.limit = limit
        self._store = store  # needs .get(key, default) / .set(key, value)
        self._day: date = today_lagos()
        self._count = int(store.get(self._key(), "0")) if store else 0

    def _key(self) -> str:
        return f"mansa_requests_{self._day.isoformat()}"

    def _roll_day(self) -> None:
        today = today_lagos()
        if today != self._day:
            self._day = today
            self._count = int(self._store.get(self._key(), "0")) if self._store else 0

    def try_spend(self) -> bool:
        self._roll_day()
        if self._count >= self.limit:
            return False
        self._count += 1
        if self._store:
            self._store.set(self._key(), str(self._count))
        return True

    @property
    def used_today(self) -> int:
        self._roll_day()
        return self._count


class MansaClient:
    def __init__(self, settings: Settings, budget_store: Any | None = None) -> None:
        self._http = httpx.AsyncClient(
            base_url=settings.mansa_base_url,
            headers={"Authorization": f"Bearer {settings.mansa_api_key}"},
            timeout=settings.http_timeout_seconds,
        )
        self._bucket = TokenBucket(settings.mansa_requests_per_minute)
        self._budget = DailyBudget(settings.mansa_daily_request_budget, budget_store)
        self._history_unsupported = False

    @property
    def requests_used_today(self) -> int:
        return self._budget.used_today

    async def _get_json(self, path: str, params: dict | None = None) -> Any | None:
        """One GET with rate limiting, budget accounting and exponential
        backoff + jitter on retryable failures. Returns None on any final
        failure - callers degrade gracefully, a bad cycle must never crash
        the scheduler."""
        if not self._budget.try_spend():
            log.warning("Daily API budget exhausted (%s used); skipping %s",
                        self._budget.used_today, path)
            return None
        for attempt in range(MAX_ATTEMPTS):
            await self._bucket.acquire()
            try:
                resp = await self._http.get(path, params=params)
            except httpx.TransportError as exc:
                log.warning("GET %s transport error (attempt %d): %s",
                            path, attempt + 1, exc)
            else:
                if resp.status_code == 200:
                    try:
                        return resp.json()
                    except ValueError:
                        log.error("GET %s returned non-JSON body", path)
                        return None
                if resp.status_code not in RETRYABLE_STATUS:
                    log.warning("GET %s -> HTTP %d (not retrying)",
                                path, resp.status_code)
                    return None
                log.warning("GET %s -> HTTP %d (attempt %d)",
                            path, resp.status_code, attempt + 1)
            # 1.5s, 3s, 6s, ... plus jitter so retries never synchronise
            await asyncio.sleep(1.5 * (2 ** attempt) + random.uniform(0, 0.5))
        log.error("GET %s failed after %d attempts", path, MAX_ATTEMPTS)
        return None

    @staticmethod
    def _items(payload: Any) -> list[dict]:
        """Accept a bare list or a {data|stocks|results|items: [...]} wrapper -
        the docs are not explicit about which envelope each endpoint uses."""
        if payload is None:
            return []
        if isinstance(payload, list):
            return [p for p in payload if isinstance(p, dict)]
        if isinstance(payload, dict):
            for key in ("data", "stocks", "results", "items"):
                inner = payload.get(key)
                if isinstance(inner, list):
                    return [p for p in inner if isinstance(p, dict)]
            return [payload]  # single-object response
        return []

    async def get_all_quotes(self) -> list[Quote]:
        payload = await self._get_json("/api/v1/markets/exchanges/NGX/stocks")
        quotes: list[Quote] = []
        for item in self._items(payload):
            try:
                quotes.append(Quote.model_validate(item))
            except Exception:
                log.debug("Skipping unparseable quote payload: %r", item)
        if payload is not None and not quotes:
            log.error("Bulk quote endpoint returned data but nothing parsed - "
                      "response shape may differ from docs. Sample: %r",
                      self._items(payload)[:1])
        return quotes

    async def get_history(self, symbol: str, days: int) -> list[PriceBar]:
        if self._history_unsupported:
            return []
        payload = await self._get_json(
            f"/api/v1/markets/exchanges/NGX/stocks/{symbol}/history",
            params={"limit": days, "order": "asc"},
        )
        if payload is None:
            # Most likely tier-gated (Professional feature). Probe once only.
            self._history_unsupported = True
            log.info("History endpoint unavailable (likely paid tier) - price "
                     "history will accumulate from the regular polls instead.")
            return []
        bars: list[PriceBar] = []
        for item in self._items(payload):
            try:
                bars.append(PriceBar(
                    symbol=symbol,
                    day=date.fromisoformat(str(item.get("date"))[:10]),
                    open=item.get("open"),
                    high=item.get("high"),
                    low=item.get("low"),
                    close=float(item.get("close") or item.get("value") or 0) or None,
                    volume=item.get("volume"),
                ))
            except (TypeError, ValueError):
                continue
        return [b for b in bars if b.close]

    async def get_fundamentals(self, symbol: str) -> Fundamentals | None:
        payload = await self._get_json(
            f"/api/v1/markets/exchanges/NGX/stocks/{symbol}/fundamentals"
        )
        items = self._items(payload)
        if not items:
            return None
        try:
            data = {"symbol": symbol, **items[0]}
            return Fundamentals.model_validate(data)
        except Exception:
            log.warning("Unparseable fundamentals for %s: %r", symbol, items[0])
            return None

    async def get_dividends(self) -> list[DividendEvent]:
        """Mansa lists /api/v1/markets/dividends as planned-but-not-live.
        Call it optimistically; any failure just means 'not yet'."""
        payload = await self._get_json(
            "/api/v1/markets/dividends", params={"exchange": "NGX"}
        )
        events: list[DividendEvent] = []
        for item in self._items(payload):
            try:
                ex_raw = (item.get("ex_date") or item.get("exDate")
                          or item.get("ex_dividend_date"))
                amount = (item.get("amount") or item.get("dividend")
                          or item.get("dps"))
                if not ex_raw or amount is None:
                    continue
                events.append(DividendEvent(
                    symbol=item.get("symbol") or item.get("ticker") or "",
                    amount=float(amount),
                    ex_date=date.fromisoformat(str(ex_raw)[:10]),
                    source="api",
                ))
            except (TypeError, ValueError):
                continue
        return [e for e in events if e.symbol]

    async def close(self) -> None:
        await self._http.aclose()
