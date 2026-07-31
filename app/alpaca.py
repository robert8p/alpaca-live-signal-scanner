from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from collections import deque
from datetime import date, datetime, timezone
from typing import Any, AsyncIterator
from urllib.parse import unquote

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

_LIKELY_STOCK_SYMBOL = re.compile(r"^[A-Z][A-Z0-9.\-]{0,14}$")
_INVALID_SYMBOL = re.compile(r"invalid\s+symbol(?:\(s\)|s)?\s*:\s*([^\"}\]\n]+)", re.I)


class AlpacaError(RuntimeError):
    pass


class SubscriptionError(AlpacaError):
    pass


def is_likely_stock_symbol(value: Any) -> bool:
    return bool(_LIKELY_STOCK_SYMBOL.fullmatch(str(value or "").strip().upper()))


def extract_invalid_symbols(message: str) -> set[str]:
    out: set[str] = set()
    for match in _INVALID_SYMBOL.finditer(str(message)):
        for raw in match.group(1).split(","):
            symbol = unquote(raw).strip().strip("'\"").upper()
            if symbol:
                out.add(symbol)
    return out


class SlidingWindowRateLimiter:
    """Cooperative rolling-window limiter shared by every async Alpaca request."""

    def __init__(self, limit: int, window_seconds: int = 60):
        self.limit = max(1, int(limit))
        self.window_seconds = max(1, int(window_seconds))
        self._timestamps: deque[float] = deque()
        self._lock = asyncio.Lock()
        self._blocked_until = 0.0
        self.total_acquired = 0
        self.total_throttled = 0
        self.total_wait_seconds = 0.0
        self.last_throttled_at: str | None = None
        self.last_server_remaining: int | None = None
        self.last_server_reset: str | None = None

    async def acquire(self) -> None:
        while True:
            wait = 0.0
            async with self._lock:
                now = asyncio.get_running_loop().time()
                while self._timestamps and now - self._timestamps[0] >= self.window_seconds:
                    self._timestamps.popleft()
                if now < self._blocked_until:
                    wait = self._blocked_until - now
                elif len(self._timestamps) >= self.limit:
                    wait = self.window_seconds - (now - self._timestamps[0]) + 0.01
                else:
                    self._timestamps.append(now)
                    self.total_acquired += 1
                    return
            if wait > 0:
                self.total_throttled += 1
                self.total_wait_seconds += wait
                self.last_throttled_at = datetime.now(timezone.utc).isoformat()
                await asyncio.sleep(wait)

    async def penalize(self, seconds: float) -> None:
        seconds = max(0.25, float(seconds))
        async with self._lock:
            now = asyncio.get_running_loop().time()
            self._blocked_until = max(self._blocked_until, now + seconds)
            self.total_throttled += 1
            self.total_wait_seconds += seconds
            self.last_throttled_at = datetime.now(timezone.utc).isoformat()

    def observe_headers(self, headers: httpx.Headers) -> None:
        remaining = headers.get("X-RateLimit-Remaining") or headers.get("x-ratelimit-remaining")
        reset = headers.get("X-RateLimit-Reset") or headers.get("x-ratelimit-reset")
        try:
            self.last_server_remaining = int(remaining) if remaining is not None else self.last_server_remaining
        except ValueError:
            pass
        if reset:
            self.last_server_reset = str(reset)

    def diagnostics(self) -> dict[str, Any]:
        now = time.monotonic()
        active = 0
        if self._timestamps:
            active = sum(1 for ts in self._timestamps if now - ts < self.window_seconds)
        return {
            "configured_rpm": self.limit,
            "requests_in_window": active,
            "total_requests": self.total_acquired,
            "throttle_events": self.total_throttled,
            "throttle_wait_seconds": round(self.total_wait_seconds, 3),
            "last_throttled_at": self.last_throttled_at,
            "server_remaining": self.last_server_remaining,
            "server_reset": self.last_server_reset,
        }


class AlpacaClient:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.headers = {
            "APCA-API-KEY-ID": settings.alpaca_api_key,
            "APCA-API-SECRET-KEY": settings.alpaca_secret_key,
            "Accept": "application/json",
        }
        self.client = httpx.AsyncClient(
            timeout=settings.request_timeout_seconds,
            limits=httpx.Limits(max_connections=max(20, settings.effective_detail_concurrency * 4)),
        )
        self.market_limiter = SlidingWindowRateLimiter(
            settings.alpaca_market_data_rpm, settings.alpaca_rate_window_seconds
        )
        self.trading_limiter = SlidingWindowRateLimiter(
            settings.alpaca_trading_api_rpm, settings.alpaca_rate_window_seconds
        )
        self.rate_limit_responses = 0
        self.stream_reconnects = 0

    async def close(self) -> None:
        await self.client.aclose()

    def diagnostics(self) -> dict[str, Any]:
        return {
            "plan": self.settings.alpaca_plan,
            "feed": self.settings.scanner_feed,
            "market_data": self.market_limiter.diagnostics(),
            "trading_api": self.trading_limiter.diagnostics(),
            "http_429_responses": self.rate_limit_responses,
            "stream_reconnects": self.stream_reconnects,
            "effective_detail_concurrency": self.settings.effective_detail_concurrency,
        }

    def note_stream_reconnect(self) -> None:
        self.stream_reconnects += 1

    def _limiter(self, url: str) -> SlidingWindowRateLimiter:
        return self.market_limiter if url.startswith(self.settings.alpaca_data_base_url) else self.trading_limiter

    def _retry_after(self, response: httpx.Response, fallback: float) -> float:
        raw = response.headers.get("Retry-After")
        if raw:
            try:
                return min(self.settings.alpaca_max_retry_after_seconds, max(0.25, float(raw)))
            except ValueError:
                pass
        reset = response.headers.get("X-RateLimit-Reset") or response.headers.get("x-ratelimit-reset")
        if reset:
            try:
                seconds = float(reset) - time.time()
                if seconds > 0:
                    return min(self.settings.alpaca_max_retry_after_seconds, seconds + 0.25)
            except ValueError:
                pass
        return min(self.settings.alpaca_max_retry_after_seconds, max(1.0, fallback))

    async def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
    ) -> Any:
        last: Exception | None = None
        transient_attempt = 0
        rate_limit_attempt = 0
        limiter = self._limiter(url)
        attempts = max(3, self.settings.max_http_retries)

        while True:
            await limiter.acquire()
            try:
                response = await self.client.request(
                    method, url, headers=self.headers, params=params
                )
                limiter.observe_headers(response.headers)
                if response.status_code < 400:
                    if self.settings.request_pause_seconds:
                        await asyncio.sleep(self.settings.request_pause_seconds)
                    return response.json() if response.content else None

                if response.status_code in {401, 403}:
                    raise SubscriptionError(
                        f"Alpaca HTTP {response.status_code}: {response.text[:1500]}"
                    )
                if response.status_code in {409, 422} and (
                    "subscription" in response.text.lower()
                    or "feed" in response.text.lower()
                ):
                    raise SubscriptionError(
                        f"Alpaca HTTP {response.status_code}: {response.text[:1500]}"
                    )

                if response.status_code == 429:
                    self.rate_limit_responses += 1
                    rate_limit_attempt += 1
                    if rate_limit_attempt > self.settings.alpaca_max_rate_limit_retries:
                        raise AlpacaError(
                            "Alpaca continued returning HTTP 429 after the configured extended wait budget"
                        )
                    wait = self._retry_after(response, min(60.0, 2 ** min(6, rate_limit_attempt)))
                    logger.warning(
                        "Alpaca rate limit reached; pausing %.2fs then resuming (%d/%d)",
                        wait,
                        rate_limit_attempt,
                        self.settings.alpaca_max_rate_limit_retries,
                    )
                    await limiter.penalize(wait)
                    await asyncio.sleep(wait)
                    continue

                if response.status_code not in {408, 425, 500, 502, 503, 504, 520, 522, 524}:
                    raise AlpacaError(
                        f"Alpaca HTTP {response.status_code}: {response.text[:1500]}"
                    )
                last = AlpacaError(
                    f"Alpaca HTTP {response.status_code}: {response.text[:1500]}"
                )
                wait = self._retry_after(response, min(30.0, 2**transient_attempt + random.random()))
            except (httpx.HTTPError, asyncio.TimeoutError) as exc:
                last = exc
                wait = min(30.0, 2**transient_attempt + random.random())

            transient_attempt += 1
            if transient_attempt >= attempts:
                raise AlpacaError(f"Alpaca request failed after retries: {last}")
            await asyncio.sleep(wait)

    async def verify_feed(self, feed: str) -> dict[str, Any]:
        try:
            data = await self._request(
                "GET",
                f"{self.settings.alpaca_data_base_url}/v2/stocks/AAPL/snapshot",
                params={"feed": feed},
            )
            return {"ok": True, "feed": feed, "sample": bool(data)}
        except SubscriptionError as exc:
            return {"ok": False, "feed": feed, "error": str(exc)}

    async def get_assets(self) -> list[dict[str, Any]]:
        data = await self._request(
            "GET",
            f"{self.settings.alpaca_trading_base_url}/v2/assets",
            params={"status": "active", "asset_class": "us_equity"},
        )
        rows = data if isinstance(data, list) else []
        return [
            row
            for row in rows
            if row.get("tradable")
            and row.get("status") == "active"
            and str(row.get("exchange") or "").upper() != "OTC"
            and is_likely_stock_symbol(row.get("symbol"))
        ]

    async def get_calendar(self, start: date, end: date) -> list[dict[str, Any]]:
        data = await self._request(
            "GET",
            f"{self.settings.alpaca_trading_base_url}/v2/calendar",
            params={"start": start.isoformat(), "end": end.isoformat()},
        )
        return data if isinstance(data, list) else []

    async def get_snapshots(self, symbols: list[str], *, feed: str) -> dict[str, dict[str, Any]]:
        if not symbols:
            return {}
        data = await self._request(
            "GET",
            f"{self.settings.alpaca_data_base_url}/v2/stocks/snapshots",
            params={"symbols": ",".join(symbols), "feed": feed},
        )
        return data if isinstance(data, dict) else {}

    async def get_snapshot_chunks(
        self,
        symbols: list[str],
        *,
        feed: str,
        chunk_size: int = 200,
        concurrency: int | None = None,
    ) -> dict[str, dict[str, Any]]:
        effective = min(concurrency or self.settings.effective_detail_concurrency, self.settings.effective_detail_concurrency)
        semaphore = asyncio.Semaphore(max(1, effective))
        out: dict[str, dict[str, Any]] = {}

        async def one(chunk: list[str]) -> None:
            async with semaphore:
                try:
                    out.update(await self.get_snapshots(chunk, feed=feed))
                except AlpacaError as exc:
                    invalid = extract_invalid_symbols(str(exc))
                    if invalid:
                        clean = [s for s in chunk if s not in invalid]
                        if clean:
                            out.update(await self.get_snapshots(clean, feed=feed))
                        return
                    raise

        await asyncio.gather(
            *(one(symbols[i : i + chunk_size]) for i in range(0, len(symbols), chunk_size))
        )
        return out

    async def iter_trades(
        self,
        symbol: str,
        *,
        start: datetime,
        end: datetime,
        feed: str,
        max_pages: int | None = None,
    ) -> AsyncIterator[list[dict[str, Any]]]:
        token: str | None = None
        pages = 0
        while True:
            params: dict[str, Any] = {
                "start": start.isoformat(),
                "end": end.isoformat(),
                "feed": feed,
                "limit": 10000,
                "sort": "asc",
            }
            if token:
                params["page_token"] = token
            data = await self._request(
                "GET",
                f"{self.settings.alpaca_data_base_url}/v2/stocks/{symbol}/trades",
                params=params,
            )
            yield list((data or {}).get("trades") or [])
            pages += 1
            token = (data or {}).get("next_page_token")
            if not token or (max_pages is not None and pages >= max_pages):
                return

    async def iter_quotes(
        self,
        symbol: str,
        *,
        start: datetime,
        end: datetime,
        feed: str,
        max_pages: int | None = None,
    ) -> AsyncIterator[list[dict[str, Any]]]:
        token: str | None = None
        pages = 0
        while True:
            params: dict[str, Any] = {
                "start": start.isoformat(),
                "end": end.isoformat(),
                "feed": feed,
                "limit": 10000,
                "sort": "asc",
            }
            if token:
                params["page_token"] = token
            data = await self._request(
                "GET",
                f"{self.settings.alpaca_data_base_url}/v2/stocks/{symbol}/quotes",
                params=params,
            )
            yield list((data or {}).get("quotes") or [])
            pages += 1
            token = (data or {}).get("next_page_token")
            if not token or (max_pages is not None and pages >= max_pages):
                return

    async def get_corporate_actions(
        self,
        *,
        start: date,
        end: date,
        types: str | None = None,
    ) -> list[dict[str, Any]]:
        token: str | None = None
        rows: list[dict[str, Any]] = []
        while True:
            params: dict[str, Any] = {
                "start": start.isoformat(),
                "end": end.isoformat(),
                "region": "us",
                "limit": 1000,
                "sort": "asc",
            }
            if types:
                params["types"] = types
            if token:
                params["page_token"] = token
            data = await self._request(
                "GET",
                f"{self.settings.alpaca_data_base_url}/v1/corporate-actions",
                params=params,
            )
            payload = (data or {}).get("corporate_actions") or (data or {}).get("data") or []
            if isinstance(payload, dict):
                for group_name, values in payload.items():
                    if not isinstance(values, list):
                        continue
                    for value in values:
                        row = dict(value)
                        row.setdefault("corporate_action_type", group_name)
                        rows.append(row)
            elif isinstance(payload, list):
                rows.extend(dict(value) for value in payload)
            token = (data or {}).get("next_page_token")
            if not token:
                return rows

    async def get_bars(
        self,
        symbols: list[str],
        *,
        start: datetime,
        end: datetime,
        timeframe: str,
        feed: str,
        adjustment: str = "raw",
    ) -> dict[str, list[dict[str, Any]]]:
        active_symbols = list(dict.fromkeys(symbols))
        if not active_symbols:
            return {}
        token: str | None = None
        out: dict[str, list[dict[str, Any]]] = {}
        while True:
            params: dict[str, Any] = {
                "symbols": ",".join(active_symbols),
                "start": start.isoformat(),
                "end": end.isoformat(),
                "timeframe": timeframe,
                "feed": feed,
                "adjustment": adjustment,
                "limit": 10000,
                "sort": "asc",
            }
            if token:
                params["page_token"] = token
            try:
                data = await self._request(
                    "GET",
                    f"{self.settings.alpaca_data_base_url}/v2/stocks/bars",
                    params=params,
                )
            except AlpacaError as exc:
                invalid = extract_invalid_symbols(str(exc))
                clean = [symbol for symbol in active_symbols if symbol not in invalid]
                if invalid and clean and token is None:
                    logger.warning("Removing invalid symbols from bar batch: %s", sorted(invalid))
                    active_symbols = clean
                    out = {}
                    continue
                if invalid and not clean:
                    return {}
                raise
            for symbol, rows in ((data or {}).get("bars") or {}).items():
                out.setdefault(symbol, []).extend(rows or [])
            token = (data or {}).get("next_page_token")
            if not token:
                return out
