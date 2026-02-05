from __future__ import annotations
import asyncio
import time
from typing import Any, Dict, List, Optional
import httpx

from .config import (
    GATE_BASE_URL, MAX_CONCURRENCY, MIN_REQUEST_INTERVAL_S, RETRY_429_BACKOFF_S
)

class RateLimiter:
    def __init__(self, min_interval_s: float):
        self.min_interval_s = min_interval_s
        self._lock = asyncio.Lock()
        self._last = 0.0

    async def wait(self):
        async with self._lock:
            now = time.monotonic()
            delta = now - self._last
            if delta < self.min_interval_s:
                await asyncio.sleep(self.min_interval_s - delta)
            self._last = time.monotonic()

class GateClient:
    def __init__(self):
        self._client = httpx.AsyncClient(base_url=GATE_BASE_URL, timeout=20.0)
        self._sem = asyncio.Semaphore(MAX_CONCURRENCY)
        self._rl = RateLimiter(MIN_REQUEST_INTERVAL_S)

    async def close(self):
        await self._client.aclose()

    async def _get(self, path: str, params: Optional[Dict[str, Any]] = None) -> Any:
        # Conservative: serialized min-interval + bounded concurrency + retry on 429/5xx
        for attempt in range(6):
            async with self._sem:
                await self._rl.wait()
                r = await self._client.get(path, params=params)
            if r.status_code == 200:
                return r.json()
            if r.status_code == 429:
                await asyncio.sleep(RETRY_429_BACKOFF_S * (attempt + 1))
                continue
            if 500 <= r.status_code < 600:
                await asyncio.sleep(0.25 * (attempt + 1))
                continue
            # non-retryable
            r.raise_for_status()
        # last try raise
        r.raise_for_status()

    async def spot_tickers(self, currency_pair: Optional[str] = None) -> List[Dict[str, Any]]:
        params = {"currency_pair": currency_pair} if currency_pair else None
        data = await self._get("/spot/tickers", params=params)
        # API returns list
        return data if isinstance(data, list) else []

    async def order_book(self, currency_pair: str, limit: int = 50, with_id: bool = False) -> Dict[str, Any]:
        params = {"currency_pair": currency_pair, "limit": limit, "with_id": str(with_id).lower()}
        return await self._get("/spot/order_book", params=params)

    async def candlesticks(self, currency_pair: str, interval: str, limit: int, from_ts: int | None = None, to_ts: int | None = None) -> List[Any]:
        params = {"currency_pair": currency_pair, "interval": interval, "limit": limit}
        # Gate uses 'from'/'to' query params as unix seconds
        if from_ts is not None:
            params["from"] = int(from_ts)
        if to_ts is not None:
            params["to"] = int(to_ts)
        data = await self._get("/spot/candlesticks", params=params)
        return data if isinstance(data, list) else []
