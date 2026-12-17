"""HTTP client for the NGN Market API.

Free plan constraints:
- auth: Authorization: Bearer <key>
- limits: 3,000 calls/month, 30/minute
- bulk: GET /companies?limit=200 returns every NGX stock in one request
- history and dividends are paid endpoints, so they return [] here

The client keeps the last company list in memory so fundamentals can be built
from the same bulk response without spending extra calls.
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
PAGE_LIMIT = 200


class TokenBucket:
    """Token-bucket rate limiter: capacity N, refills N/60 per second."""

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
    """Counts requests per Lagos day and persists the count in app_settings."""

    def __init__(self, limit: int, store: Any | None = None) -> None:
        self.limit = limit
        self._store = store
        self._day: date = today_lagos()
        self._count = int(store.get(self._key(), "0")) if store else 0

    def _key(self) -> str:
        return f"ngn_market_requests_{self._day.isoformat()}"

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


class NGNMarketClient:
    def __init__(
        self,
        settings: Settings,
        budget_store: Any | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._http = httpx.AsyncClient(
            base_url=settings.ngn_market_base_url.rstrip("/"),
            headers={
                "Authorization": f"Bearer {settings.ngn_market_api_key}",
                "Accept": "application/json",
            },
            timeout=settings.http_timeout_seconds,
            transport=transport,
        )
        self._bucket = TokenBucket(settings.ngn_market_requests_per_minute)
        self._budget = DailyBudget(
            settings.ngn_market_daily_request_budget, budget_store
        )
        self._companies: dict[str, dict] = {}
        self.last_meta: dict[str, Any] = {}

    @property
    def requests_used_today(self) -> int:
        return self._budget.used_today

    @property
    def calls_remaining(self) -> int | None:
        value = self.last_meta.get("calls_remaining")
        if isinstance(value, (int, float)):
            return int(value)
        return None

    async def _get_json(
        self, path: str, params: dict[str, Any] | None = None
    ) -> Any | None:
        """Return parsed JSON, or None after a final failure."""
        if not self._budget.try_spend():
            log.warning(
                "Daily API budget exhausted (%s used); skipping %s",
                self._budget.used_today,
                path,
            )
            return None

        for attempt in range(MAX_ATTEMPTS):
            await self._bucket.acquire()
            try:
                resp = await self._http.get(path, params=params)
            except httpx.TransportError as exc:
                log.warning(
                    "GET %s transport error (attempt %d): %s",
                    path,
                    attempt + 1,
                    exc,
                )
            else:
                if resp.status_code == 200:
                    try:
                        payload = resp.json()
                    except ValueError:
                        log.error("GET %s returned non-JSON body", path)
                        return None
                    if isinstance(payload, dict):
                        meta = payload.get("meta")
                        if isinstance(meta, dict):
                            self.last_meta = meta
                        if payload.get("success") is False:
                            log.error("GET %s returned success=false: %r", path, payload)
                            return None
                    return payload
                if resp.status_code not in RETRYABLE_STATUS:
                    log.warning(
                        "GET %s -> HTTP %d (not retrying): %s",
                        path,
                        resp.status_code,
                        resp.text[:200],
                    )
                    return None
                log.warning(
                    "GET %s -> HTTP %d (attempt %d)",
                    path,
                    resp.status_code,
                    attempt + 1,
                )
            await asyncio.sleep(1.5 * (2**attempt) + random.uniform(0, 0.5))

        log.error("GET %s failed after %d attempts", path, MAX_ATTEMPTS)
        return None

    @staticmethod
    def _rows(payload: Any) -> list[dict]:
        """Handle the {data: {data: [...], pagination: {...}}} envelope."""
        if not isinstance(payload, dict):
            return []
        data = payload.get("data")
        if isinstance(data, dict):
            rows = data.get("data")
            if isinstance(rows, list):
                return [row for row in rows if isinstance(row, dict)]
        if isinstance(data, list):
            return [row for row in data if isinstance(row, dict)]
        return []

    @staticmethod
    def _pagination(payload: Any) -> dict:
        if not isinstance(payload, dict):
            return {}
        data = payload.get("data")
        if not isinstance(data, dict):
            return {}
        pagination = data.get("pagination")
        return pagination if isinstance(pagination, dict) else {}

    async def get_all_quotes(self) -> list[Quote]:
        quotes: list[Quote] = []
        page = 1

        while True:
            payload = await self._get_json(
                "/companies",
                params={
                    "page": page,
                    "limit": PAGE_LIMIT,
                    "sort": "market_cap",
                    "order": "desc",
                },
            )
            if payload is None:
                break

            rows = self._rows(payload)
            for row in rows:
                try:
                    quote = Quote.model_validate(row)
                except Exception:
                    log.debug("Skipping unparseable quote payload: %r", row)
                    continue
                quotes.append(quote)
                self._companies[quote.symbol] = row

            pagination = self._pagination(payload)
            total_pages = int(pagination.get("total_pages") or 1)
            if page >= total_pages or not rows:
                break
            page += 1

        if not quotes:
            log.error(
                "Company list returned no parseable quotes - response shape "
                "may differ from the docs"
            )
        return quotes

    async def get_history(self, symbol: str, days: int) -> list[PriceBar]:
        """Daily OHLCV is a paid NGN Market feature. History accumulates from
        the regular polls on the free plan."""
        return []

    async def get_fundamentals(self, symbol: str) -> Fundamentals | None:
        row = self._companies.get(symbol.upper())
        if not row:
            return None
        try:
            return Fundamentals(
                symbol=symbol,
                pe=row.get("pe_ratio") or row.get("pe"),
                eps=row.get("eps"),
                dividend_yield=(
                    row.get("dividend_yield")
                    or row.get("dividend_yield_percent")
                ),
                market_cap=row.get("market_cap"),
                sector=row.get("sector"),
                revenue=row.get("revenue"),
            )
        except Exception:
            log.warning("Unparseable fundamentals for %s: %r", symbol, row)
            return None

    async def get_dividends(self) -> list[DividendEvent]:
        """Dividends are a paid NGN Market endpoint. Manual /div entries and
        news alerts remain the source on the free plan."""
        return []

    async def close(self) -> None:
        await self._http.aclose()
