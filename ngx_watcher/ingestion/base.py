"""The interface every market-data source implements.

A `Protocol` is structural typing: MansaClient and MockClient never inherit
from this class, they just happen to have these methods, and that is enough
for the type checker. The rest of the app depends only on this shape, which
is what lets us swap real and mock data with one config flag.
"""

from typing import Protocol

from ngx_watcher.models import DividendEvent, Fundamentals, PriceBar, Quote


class MarketDataClient(Protocol):
    async def get_all_quotes(self) -> list[Quote]:
        """Latest snapshot for every NGX-listed stock (one bulk request)."""
        ...

    async def get_history(self, symbol: str, days: int) -> list[PriceBar]:
        """Daily OHLCV history. May legitimately return [] (paid-tier feature
        on Mansa's free plan); price history then accumulates from polling."""
        ...

    async def get_fundamentals(self, symbol: str) -> Fundamentals | None:
        ...

    async def get_dividends(self) -> list[DividendEvent]:
        """Upcoming dividends. Mansa's endpoint is announced but not live yet,
        so the real client returns [] until it ships."""
        ...

    async def close(self) -> None:
        ...
