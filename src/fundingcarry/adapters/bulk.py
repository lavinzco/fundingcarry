"""BULK Exchange read-only adapter (https://mainnet-api1.bulk.trade/api/v1)."""

from __future__ import annotations

import asyncio
from typing import Any, Optional

from fundingcarry.adapters.base import BaseExchangeAdapter, next_top_of_hour
from fundingcarry.models import MarketSnapshot, OrderBookLevel, OrderBookTop5, utc_now
from fundingcarry.normalize import (
    normalize_funding_rate,
    normalize_symbol,
    parse_optional_float,
)


def _parse_levels(raw_levels: Any, descending: bool) -> tuple[OrderBookLevel, ...]:
    levels: list[OrderBookLevel] = []
    if not isinstance(raw_levels, list):
        return ()
    for item in raw_levels:
        if isinstance(item, dict):
            px = parse_optional_float(item.get("price") or item.get("px"))
            sz = parse_optional_float(item.get("size") or item.get("sz") or item.get("qty"))
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            px = parse_optional_float(item[0])
            sz = parse_optional_float(item[1])
        else:
            continue
        if px and sz and px > 0 and sz > 0:
            levels.append(OrderBookLevel(price=px, size=sz))
    levels.sort(key=lambda x: x.price, reverse=descending)
    return tuple(levels[:5])


class BulkAdapter(BaseExchangeAdapter):
    """Adapter for BULK Exchange REST market data."""

    async def get_orderbook_top5(self, raw_symbol: str) -> Optional[OrderBookTop5]:
        data = await self._get_json("/l2Book", params={"symbol": raw_symbol, "depth": 5})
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
        data = await self._get_json("/tickers")
        rows = data.get("data", data) if isinstance(data, dict) else data
        if not isinstance(rows, list):
            return []

        sem = asyncio.Semaphore(5)

        async def _build_one(row: dict[str, Any]) -> Optional[MarketSnapshot]:
            raw_sym = str(row.get("symbol") or row.get("market") or "").strip()
            if not raw_sym:
                return None
            sym = normalize_symbol(raw_sym)
            raw_rate = row.get("fundingRate") if "fundingRate" in row else row.get("funding_rate")
            rate_1h = normalize_funding_rate(self.name, raw_rate, self.cfg)
            mark = parse_optional_float(row.get("markPrice") or row.get("mark_price") or row.get("lastPrice")) or 0.0
            index = parse_optional_float(row.get("indexPrice") or row.get("index_price") or mark) or 0.0
            oi = parse_optional_float(row.get("openInterestUsd") or row.get("open_interest_usd") or row.get("openInterest")) or 0.0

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
                index_price=index,
                open_interest_usd=oi,
                orderbook=ob,
                timestamp=utc_now(),
                unit_verified=self.cfg.unit_verified,
            )

        results = await asyncio.gather(*(_build_one(r) for r in rows if isinstance(r, dict)))
        return [s for s in results if s is not None]
