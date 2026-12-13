"""Unified async exchange adapter interface (Phase 1 read-only + Phase 2 stubs)."""

from __future__ import annotations

import asyncio
import time
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import httpx

from fundingcarry.config import ExchangeConfig
from fundingcarry.models import MarketSnapshot, OrderBookTop5, VenueHealth, utc_now
from fundingcarry.normalize import validate_snapshot


class AsyncRateLimiter:
    """Simple token-spacing rate limiter for async HTTP requests."""

    def __init__(self, rate_per_second: float) -> None:
        self._min_interval = 1.0 / max(rate_per_second, 0.1)
        self._lock = asyncio.Lock()
        self._last_ts = 0.0

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            wait = self._min_interval - (now - self._last_ts)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_ts = time.monotonic()


def next_top_of_hour(interval_hours: float = 1.0) -> datetime:
    """Estimate next funding settlement timestamp aligned to UTC hour multiples."""
    now = utc_now()
    step = max(int(round(interval_hours)), 1)
    next_hour = ((now.hour // step) + 1) * step
    day_offset = next_hour // 24
    hour_mod = next_hour % 24
    base = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(
        days=day_offset, hours=hour_mod
    )
    return base


class BaseExchangeAdapter(ABC):
    """Unified PerpDEX adapter contract."""

    def __init__(self, cfg: ExchangeConfig) -> None:
        self.cfg = cfg
        self.name = cfg.name
        self._limiter = AsyncRateLimiter(cfg.rate_limit_rps)
        self._client: Optional[httpx.AsyncClient] = None
        self.last_health: VenueHealth = VenueHealth(
            exchange=cfg.name,
            ok=False,
            enabled_for_trading=cfg.enabled_for_trading,
            unit_verified=cfg.unit_verified,
            markets_count=0,
            valid_markets_count=0,
            latency_ms=0.0,
            last_update=None,
            error="not_polled_yet",
        )

    async def start(self) -> None:
        if self._client is None:
            self._client = httpx.AsyncClient(
                base_url=self.cfg.base_url or "",
                timeout=httpx.Timeout(10.0, connect=5.0),
                headers={"User-Agent": "fundingcarry/0.1"},
            )

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def _get_json(self, path: str, params: Optional[dict[str, Any]] = None) -> Any:
        await self.start()
        assert self._client is not None
        await self._limiter.acquire()
        resp = await self._client.get(path, params=params)
        resp.raise_for_status()
        return resp.json()

    async def _post_json(self, path: str, payload: dict[str, Any]) -> Any:
        await self.start()
        assert self._client is not None
        await self._limiter.acquire()
        resp = await self._client.post(path, json=payload)
        resp.raise_for_status()
        return resp.json()

    @abstractmethod
    async def get_funding_rates(self) -> list[MarketSnapshot]:
        """Fetch raw/normalized funding rates, mark/index prices, and OI."""

    @abstractmethod
    async def get_orderbook_top5(self, raw_symbol: str) -> Optional[OrderBookTop5]:
        """Fetch top-5 orderbook levels for a venue-native symbol."""

    async def fetch_snapshots(self) -> list[MarketSnapshot]:
        """Poll markets + orderbooks, apply hard validation, and record venue health."""
        t0 = time.perf_counter()
        try:
            raw_snaps = await self.get_funding_rates()
            validated = [validate_snapshot(s, self.cfg) for s in raw_snaps]
            valid_count = sum(1 for s in validated if s.is_valid)
            latency_ms = (time.perf_counter() - t0) * 1000.0
            self.last_health = VenueHealth(
                exchange=self.name,
                ok=True,
                enabled_for_trading=self.cfg.enabled_for_trading,
                unit_verified=self.cfg.unit_verified,
                markets_count=len(validated),
                valid_markets_count=valid_count,
                latency_ms=latency_ms,
                last_update=utc_now(),
                error="",
            )
            return validated
        except Exception as exc:
            latency_ms = (time.perf_counter() - t0) * 1000.0
            self.last_health = VenueHealth(
                exchange=self.name,
                ok=False,
                enabled_for_trading=self.cfg.enabled_for_trading,
                unit_verified=self.cfg.unit_verified,
                markets_count=0,
                valid_markets_count=0,
                latency_ms=latency_ms,
                last_update=self.last_health.last_update,
                error=f"{type(exc).__name__}: {exc}",
            )
            return []

    # --- Phase 2 Execution & Account Stubs ---
    async def get_positions(self) -> list[dict[str, Any]]:
        raise NotImplementedError("Phase 2: authenticated account query not enabled yet.")

    async def get_balances(self) -> dict[str, float]:
        raise NotImplementedError("Phase 2: authenticated balance query not enabled yet.")

    async def place_order(
        self,
        raw_symbol: str,
        side: str,
        size: float,
        price: Optional[float] = None,
        order_type: str = "IOC",
    ) -> dict[str, Any]:
        raise NotImplementedError("Phase 2: live order placement not enabled in Phase 1.")

    async def cancel_order(self, raw_symbol: str, order_id: str) -> bool:
        raise NotImplementedError("Phase 2: live order cancellation not enabled in Phase 1.")
