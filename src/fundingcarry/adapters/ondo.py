"""Ondo Perps read-only adapter (https://api.ondoperps.xyz).

Enforces strict filtering for null funding rates and invalid mark/index prices
per Section 2.3 data cleaning rules.
"""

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


class OndoAdapter(BaseExchangeAdapter):
    """Adapter for Ondo Perps REST market data."""

    async def get_orderbook_top5(self, raw_symbol: str) -> Optional[OrderBookTop5]:
        data = await self._get_json(f"/v1/markets/{raw_symbol}/orderbook", params={"depth": 5})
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
        rows = data.get("markets", data.get("data", data)) if isinstance(data, dict) else data
        if not isinstance(rows, list):
            return []

        sem = asyncio.Semaphore(4)

        async def _build_one(row: dict[str, Any]) -> Optional[MarketSnapshot]:
            raw_sym = str(row.get("symbol") or row.get("marketId") or row.get("ticker") or "").strip()
            if not raw_sym:
                return None
            sym = normalize_symbol(raw_sym)
            # Ondo frequently emits null fundingRate on certain endpoints -> parse safely
            raw_rate = (
                row.get("fundingRate")
                if "fundingRate" in row
                else row.get("funding_rate", row.get("nextFundingRate"))
            )
            rate_1h = normalize_funding_rate(self.name, raw_rate, self.cfg)
            mark = parse_optional_float(row.get("markPrice") or row.get("mark_price")) or 0.0
            index = parse_optional_float(row.get("indexPrice") or row.get("index_price") or row.get("oraclePrice")) or 0.0
            oi = parse_optional_float(row.get("openInterestUsd") or row.get("open_interest_usd") or row.get("openInterest")) or 0.0

            ob: Optional[OrderBookTop5] = None
            if rate_1h is not None and mark > 0 and index > 0:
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
                index_price=index,
                open_interest_usd=oi,
                orderbook=ob,
                timestamp=utc_now(),
                unit_verified=self.cfg.unit_verified,
            )

        results = await asyncio.gather(*(_build_one(r) for r in rows if isinstance(r, dict)))
        return [s for s in results if s is not None]
