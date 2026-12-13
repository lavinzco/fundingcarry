"""Arcus read-only adapter (https://api.arcus.xyz/v1/markets)."""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from fundingcarry.adapters.base import BaseExchangeAdapter, next_top_of_hour
from fundingcarry.adapters.bulk import _parse_levels
from fundingcarry.models import MarketSnapshot, OrderBookTop5, utc_now
from fundingcarry.normalize import (
    normalize_funding_rate,
    normalize_symbol,
    parse_optional_float,
)


class ArcusAdapter(BaseExchangeAdapter):
    """Adapter for Arcus REST market data (dYdX-style CLOB)."""

    async def get_orderbook_top5(self, raw_symbol: str) -> Optional[OrderBookTop5]:
        data = await self._get_json(f"/v1/orderbooks/{raw_symbol}", params={"limit": 5})
        book = data.get("data", data) if isinstance(data, dict) else {}
        bids = _parse_levels(book.get("bids"), descending=True)
        asks = _parse_levels(book.get("asks"), descending=False)
        if not bids or not asks:
            return None
        return OrderBookTop5(
            exchange=self.name,
            symbol=normalize_symbol(raw_symbol),
            raw_symbol=raw_symbol,
            bids=bids,
            asks=asks,
            timestamp=utc_now(),
        )

    async def get_funding_rates(self) -> list[MarketSnapshot]:
        data = await self._get_json("/v1/markets")
        if isinstance(data, dict):
            markets_obj = data.get("markets", data.get("data", data))
            if isinstance(markets_obj, dict):
                rows = [{"symbol": k, **(v if isinstance(v, dict) else {})} for k, v in markets_obj.items()]
            elif isinstance(markets_obj, list):
                rows = [r for r in markets_obj if isinstance(r, dict)]
            else:
                rows = []
        elif isinstance(data, list):
            rows = [r for r in data if isinstance(r, dict)]
        else:
            rows = []

        sem = asyncio.Semaphore(5)

        async def _build_one(row: dict[str, Any]) -> Optional[MarketSnapshot]:
            raw_sym = str(row.get("ticker") or row.get("symbol") or row.get("market") or "").strip()
            if not raw_sym:
                return None
            sym = normalize_symbol(raw_sym)
            raw_rate = (
                row.get("nextFundingRate")
                if "nextFundingRate" in row
                else row.get("fundingRate", row.get("funding_rate"))
            )
            rate_1h = normalize_funding_rate(self.name, raw_rate, self.cfg)
            oracle = parse_optional_float(row.get("oraclePrice") or row.get("indexPrice")) or 0.0
            mark = parse_optional_float(row.get("markPrice") or row.get("midPrice") or oracle) or 0.0
            oi_base = parse_optional_float(row.get("openInterest")) or 0.0
            oi_usd = parse_optional_float(row.get("openInterestUsd")) or (oi_base * mark)

            ob: Optional[OrderBookTop5] = None
            async with sem:
                try:
                    ob = await self.get_orderbook_top5(raw_sym)
                except Exception:
                    ob = None

            return MarketSnapshot(
                exchange=self.name,
                symbol=sym,
                raw_symbol=raw_sym,
                funding_rate_1h=rate_1h,
                raw_funding_rate=parse_optional_float(raw_rate),
                settlement_interval_hours=self.cfg.settlement_interval_hours,
                next_funding_time=next_top_of_hour(self.cfg.settlement_interval_hours),
                mark_price=mark,
                index_price=oracle,
                open_interest_usd=oi_usd,
                orderbook=ob,
                timestamp=utc_now(),
                unit_verified=self.cfg.unit_verified,
            )

        results = await asyncio.gather(*(_build_one(r) for r in rows))
        return [s for s in results if s is not None]
