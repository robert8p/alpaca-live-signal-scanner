from app.alpaca import extract_invalid_symbols, is_likely_stock_symbol


def test_likely_stock_symbols():
    assert is_likely_stock_symbol("AAPL")
    assert is_likely_stock_symbol("BRK.B")
    assert is_likely_stock_symbol("ABC-1")


def test_rejects_cusip_like_identifier():
    assert not is_likely_stock_symbol("0029900E0")


def test_extracts_invalid_symbols():
    message = 'Alpaca HTTP 400: {"message":"invalid symbol: 0029900E0, BAD$"}'
    assert extract_invalid_symbols(message) == {"0029900E0", "BAD$"}

import pytest
from app.alpaca import SlidingWindowRateLimiter


@pytest.mark.asyncio
async def test_rate_limiter_records_budget_usage():
    limiter = SlidingWindowRateLimiter(10, 60)
    await limiter.acquire()
    await limiter.acquire()
    diagnostic = limiter.diagnostics()
    assert diagnostic["configured_rpm"] == 10
    assert diagnostic["requests_in_window"] == 2
    assert diagnostic["total_requests"] == 2

from dataclasses import replace
import httpx
from app.alpaca import AlpacaClient
from app.config import settings as base_settings


@pytest.mark.asyncio
async def test_http_429_waits_and_resumes_same_request():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "0.01"}, json={"message": "rate limit"})
        return httpx.Response(200, json={"ok": True})

    cfg = replace(
        base_settings,
        alpaca_api_key="key",
        alpaca_secret_key="secret",
        alpaca_market_data_rpm=1000,
        alpaca_max_rate_limit_retries=3,
    )
    client = AlpacaClient(cfg)
    await client.client.aclose()
    client.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        result = await client._request("GET", f"{cfg.alpaca_data_base_url}/test")
    finally:
        await client.close()
    assert result == {"ok": True}
    assert calls == 2
    assert client.rate_limit_responses == 1

from datetime import datetime, timezone


@pytest.mark.asyncio
async def test_multisymbol_bars_remove_invalid_symbol_and_resume():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        symbols = request.url.params.get("symbols")
        if "BAD$" in symbols:
            return httpx.Response(400, json={"message": "invalid symbol: BAD$"})
        return httpx.Response(
            200,
            json={
                "bars": {
                    "AAPL": [
                        {"t": "2026-07-31T13:00:00Z", "o": 1, "h": 1, "l": 1, "c": 1, "v": 10}
                    ]
                },
                "next_page_token": None,
            },
        )

    cfg = replace(
        base_settings,
        alpaca_api_key="key",
        alpaca_secret_key="secret",
        alpaca_market_data_rpm=1000,
    )
    client = AlpacaClient(cfg)
    await client.client.aclose()
    client.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        rows = await client.get_bars(
            ["AAPL", "BAD$"],
            start=datetime(2026, 7, 31, 12, tzinfo=timezone.utc),
            end=datetime(2026, 7, 31, 14, tzinfo=timezone.utc),
            timeframe="1Min",
            feed="sip",
        )
    finally:
        await client.close()
    assert list(rows) == ["AAPL"]
    assert len(calls) == 2
