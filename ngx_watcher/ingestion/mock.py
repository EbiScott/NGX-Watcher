"""Synthetic market data for development without an API key.

Each symbol gets a deterministic random walk: the RNG is seeded with the
symbol name, so DANGCEM's chart is identical on every run and every machine.
That determinism matters - alert dedup and the smoke tests rely on the data
not changing between polls within the same day.

Two symbols are shaped on purpose so the engines have something to find:
- the first watchlist symbol gets a sharp sell-off into today plus a volume
  spike (triggers the RSI-extreme + volume real-time alert);
- the second gets a steady rally (triggers overbought / golden-cross paths).
Mock dividends and screener-friendly fundamentals are injected the same way.
"""

from __future__ import annotations

import random
from datetime import date, timedelta

from ngx_watcher.models import DividendEvent, Fundamentals, PriceBar, Quote
from ngx_watcher.util import today_lagos


def _weekdays_back(end: date, count: int) -> list[date]:
    """The last `count` weekdays ending at `end` (NGX trades Mon-Fri)."""
    days: list[date] = []
    d = end
    while len(days) < count:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    return list(reversed(days))


class MockClient:
    def __init__(self, seed_rows: list[tuple[str, str, str]]) -> None:
        self._meta = {sym: (name, sector) for sym, name, sector in seed_rows}
        self._symbols = [sym for sym, _, _ in seed_rows]
        self.requests_used_today = 0  # mirrors NGNMarketClient's reporting API
        self.calls_remaining = None

    def _series(self, symbol: str, days: int, end: date) -> list[PriceBar]:
        rng = random.Random(f"ngx-mock:{symbol}")
        base = 20.0 + (hash(symbol) % 600)
        dates = _weekdays_back(end, days)
        shaped = self._symbols.index(symbol) if symbol in self._symbols else -1
        price = base
        bars: list[PriceBar] = []
        for i, d in enumerate(dates):
            drift = rng.gauss(0.0005, 0.02)
            remaining = len(dates) - i
            if shaped == 0 and remaining <= 10:
                drift = -0.035 + rng.gauss(0, 0.005)   # engineered sell-off
            elif shaped == 1 and remaining <= 25:
                drift = 0.02 + rng.gauss(0, 0.004)     # engineered rally
            price = max(0.5, price * (1 + drift))
            volume = rng.randint(200_000, 2_000_000)
            if shaped == 0 and remaining == 1:
                volume *= 5                             # engineered spike
            spread = price * abs(rng.gauss(0, 0.01))
            bars.append(PriceBar(
                symbol=symbol, day=d,
                open=round(price - spread / 2, 2),
                high=round(price + spread, 2),
                low=round(max(0.1, price - spread), 2),
                close=round(price, 2),
                volume=volume,
            ))
        return bars

    async def get_all_quotes(self) -> list[Quote]:
        today = today_lagos()
        quotes = []
        for sym in self._symbols:
            bar = self._series(sym, 130, today)[-1]
            name, sector = self._meta[sym]
            quotes.append(Quote(
                symbol=sym, name=name, sector=sector,
                price=bar.close, open=bar.open, high=bar.high, low=bar.low,
                volume=bar.volume,
                market_cap=bar.close * 1e9 * (1 + hash(sym) % 40),
            ))
        return quotes

    async def get_history(self, symbol: str, days: int) -> list[PriceBar]:
        return self._series(symbol, days, today_lagos())

    async def get_fundamentals(self, symbol: str) -> Fundamentals | None:
        rng = random.Random(f"ngx-mock-fund:{symbol}")
        name, sector = self._meta.get(symbol, (symbol, None))
        idx = self._symbols.index(symbol) if symbol in self._symbols else 5
        # Make a couple of names deliberately screener-friendly.
        pe = 6.5 if idx in (2, 3) else round(rng.uniform(8, 35), 1)
        dy = 7.2 if idx in (3, 4) else round(rng.uniform(0.5, 5.5), 1)
        return Fundamentals(
            symbol=symbol, pe=pe, dividend_yield=dy,
            eps=round(rng.uniform(0.5, 25), 2),
            market_cap=rng.uniform(20e9, 9e12),
            sector=sector,
        )

    async def get_dividends(self) -> list[DividendEvent]:
        today = today_lagos()
        picks = self._symbols[:3]
        offsets = [2, 5, 12]
        events = []
        for sym, off in zip(picks, offsets):
            bar = self._series(sym, 5, today)[-1]
            # ~5% yield so the real-time rule has something to clear.
            events.append(DividendEvent(
                symbol=sym,
                amount=round(bar.close * 0.05, 2),
                ex_date=today + timedelta(days=off),
                payment_date=today + timedelta(days=off + 14),
                source="mock",
            ))
        return events

    async def close(self) -> None:
        return None
