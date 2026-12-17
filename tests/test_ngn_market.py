import asyncio

import httpx

from ngx_watcher.config import Settings
from ngx_watcher.ingestion.mock import MockClient
from ngx_watcher.ingestion.ngn_market import DailyBudget, NGNMarketClient


class MemoryStore:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    def get(self, key: str, default: str | None = None) -> str | None:
        return self.data.get(key, default)

    def set(self, key: str, value: str) -> None:
        self.data[key] = value


def client_with(
    handler, store: MemoryStore | None = None, budget: int = 90
) -> NGNMarketClient:
    settings = Settings(
        ngn_market_api_key="ngm_live_test",
        ngn_market_base_url="https://api.test/v1",
        ngn_market_daily_request_budget=budget,
    )
    return NGNMarketClient(
        settings,
        budget_store=store,
        transport=httpx.MockTransport(handler),
    )


def test_company_rows_map_to_quotes_and_fundamentals() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/companies"
        assert request.url.params["page"] == "1"
        assert request.headers["Authorization"] == "Bearer ngm_live_test"
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "data": [
                        {
                            "symbol": "dangcem",
                            "name": "Dangote Cement",
                            "current_price": "650.00",
                            "price_change_percent": 0.39,
                            "volume": 1200,
                            "market_cap": 1.1e12,
                            "day_high": 660,
                            "day_low": 640,
                            "prev_close": 647.5,
                            "sector": "Industrial Goods",
                        }
                    ],
                    "pagination": {"page": 1, "total_pages": 1},
                },
                "meta": {"calls_remaining": 2999},
            },
        )

    async def run() -> None:
        store = MemoryStore()
        client = client_with(handler, store)
        try:
            quotes = await client.get_all_quotes()
            assert len(quotes) == 1
            quote = quotes[0]
            assert quote.symbol == "DANGCEM"
            assert quote.price == 650.0
            assert quote.high == 660.0
            assert quote.low == 640.0
            assert quote.previous_close == 647.5
            assert quote.change_pct == 0.39
            assert client.calls_remaining == 2999
            assert client.requests_used_today == 1
            assert list(store.data.values()) == ["1"]

            fundamentals = await client.get_fundamentals("dangcem")
            assert fundamentals is not None
            assert fundamentals.symbol == "DANGCEM"
            assert fundamentals.sector == "Industrial Goods"
        finally:
            await client.close()

    asyncio.run(run())


def test_pagination_spends_one_request_per_page() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        row = {
            "symbol": f"STOCK{page}",
            "current_price": 10 + page,
            "market_cap": 100,
        }
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": {
                    "data": [row],
                    "pagination": {"page": page, "total_pages": 2},
                },
            },
        )

    async def run() -> None:
        client = client_with(handler)
        try:
            quotes = await client.get_all_quotes()
            assert [q.symbol for q in quotes] == ["STOCK1", "STOCK2"]
            assert client.requests_used_today == 2
        finally:
            await client.close()

    asyncio.run(run())


def test_paid_data_returns_empty_and_budget_stops_requests() -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"success": True, "data": {"data": []}})

    async def run() -> None:
        store = MemoryStore()
        client = client_with(handler, store, budget=1)
        try:
            assert await client.get_history("DANGCEM", 30) == []
            assert await client.get_dividends() == []
            assert calls == 0

            await client.get_all_quotes()
            await client.get_all_quotes()
            assert calls == 1
        finally:
            await client.close()

    asyncio.run(run())


def test_daily_budget_counts_independently_of_store() -> None:
    budget = DailyBudget(2, MemoryStore())
    assert budget.try_spend()
    assert budget.try_spend()
    assert not budget.try_spend()
    assert budget.used_today == 2


def test_mock_client_reports_no_remote_quota() -> None:
    client = MockClient([])
    assert client.calls_remaining is None
    assert client.requests_used_today == 0
