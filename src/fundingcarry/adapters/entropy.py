"""Entropy (HIP-3 builder-deployed venue on Hyperliquid L1) read-only adapter.

Uses Hyperliquid's public POST /info endpoint with dex="io" (configurable via hip3_dex).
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


class EntropyAdapter(BaseExchangeAdapter):
    """Adapter for Entropy HIP-3 markets via Hyperliquid /info API."""

    async def get_orderbook_top5(self, raw_symbol: str) -> Optional[OrderBookTop5]:
        data = await self._post_json("/info", {"type": "l2Book", "coin": raw_symbol})
        levels = data.get("levels") if isinstance(data, dict) else None
        if not isinstance(levels, list) or len(levels) < 2:
            return None
        bids = _parse_levels(levels[0], descending=True)
        asks = _parse_levels(levels[1], descending=False)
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
        payload: dict[str, Any] = {"type": "metaAndAssetCtxs"}
        if self.cfg.hip3_dex:
            payload["dex"] = self.cfg.hip3_dex

        data = await self._post_json("/info", payload)
        if not isinstance(data, list) or len(data) < 2:
            return []
        meta, ctxs = data[0], data[1]
        universe = meta.get("universe", []) if isinstance(meta, dict) else []
        if not isinstance(ctxs, list):
            return []

        sem = asyncio.Semaphore(5)

        async def _build_one(asset: dict[str, Any], ctx: dict[str, Any]) -> Optional[MarketSnapshot]:
            raw_sym = str(asset.get("name") or "").strip()
            if not raw_sym:
                return None
            sym = normalize_symbol(raw_sym)
            raw_rate = ctx.get("funding")
            rate_1h = normalize_funding_rate(self.name, raw_rate, self.cfg)
            mark = parse_optional_float(ctx.get("markPx")) or 0.0
            oracle = parse_optional_float(ctx.get("oraclePx") or mark) or 0.0
            oi_base = parse_optional_float(ctx.get("openInterest")) or 0.0
            oi_usd = oi_base * mark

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

        pairs = list(zip(universe, ctxs))
        results = await asyncio.gather(
            *(_build_one(a, c) for a, c in pairs if isinstance(a, dict) and isinstance(c, dict))
        )
        return [s for s in results if s is not None]
