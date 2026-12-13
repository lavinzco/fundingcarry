"""QFEX read-only adapter (REST + wss://mds.qfex.com market data stream).

Notes:
- QFEX funding defaults to 0 outside configured traditional market hours.
- Applies max_spread_bps validation via config to guard against tail spread spikes.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any, Optional

from fundingcarry.adapters.base import BaseExchangeAdapter, next_top_of_hour
from fundingcarry.adapters.bulk import _parse_levels
from fundingcarry.models import MarketSnapshot, OrderBookTop5, utc_now
from fundingcarry.normalize import (
    normalize_funding_rate,
    normalize_symbol,
    parse_optional_float,
)


class QfexAdapter(BaseExchangeAdapter):
    """Adapter for QFEX public market data (REST primary with WS snapshot fallback)."""

    async def get_orderbook_top5(self, raw_symbol: str) -> Optional[OrderBookTop5]:
        data = await self._get_json("/v1/orderbook", params={"symbol": raw_symbol, "depth": 5})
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

    async def _poll_ws_funding_once(self, timeout_s: float = 3.0) -> dict[str, dict[str, Any]]:
        """Optional short-lived WS snapshot from wss://mds.qfex.com."""
        try:
            import websockets
        except ImportError:
            return {}

        collected: dict[str, dict[str, Any]] = {}
        try:
            async with websockets.connect(self.cfg.ws_url, open_timeout=timeout_s) as ws:
                sub = {
                    "type": "subscribe",
                    "channels": ["funding", "bbo"],
                    "symbols": ["*"],
                }
                await ws.send(json.dumps(sub))
                deadline = asyncio.get_running_loop().time() + timeout_s
                while asyncio.get_running_loop().time() < deadline:
                    rem = max(0.1, deadline - asyncio.get_running_loop().time())
                    try:
                        msg = await asyncio.wait_for(ws.recv(), timeout=rem)
                    except asyncio.TimeoutError:
                        break
                    payload = json.loads(msg)
                    sym = payload.get("symbol")
                    if sym:
                        entry = collected.setdefault(sym, {})
                        entry.update(payload)
        except Exception:
            return collected
        return collected

    async def get_funding_rates(self) -> list[MarketSnapshot]:
        rows: list[dict[str, Any]] = []
        try:
            data = await self._get_json("/v1/markets")
            raw_rows = data.get("markets", data.get("data", data)) if isinstance(data, dict) else data
            if isinstance(raw_rows, list):
                rows = [r for r in raw_rows if isinstance(r, dict)]
        except Exception:
            ws_map = await self._poll_ws_funding_once()
            rows = [{"symbol": k, **v} for k, v in ws_map.items()]

        sem = asyncio.Semaphore(5)

        async def _build_one(row: dict[str, Any]) -> Optional[MarketSnapshot]:
            raw_sym = str(row.get("symbol") or row.get("instrument") or "").strip()
            if not raw_sym:
                return None
            sym = normalize_symbol(raw_sym)
            raw_rate = row.get("fundingRate") if "fundingRate" in row else row.get("funding_rate", row.get("rate"))
            rate_1h = normalize_funding_rate(self.name, raw_rate, self.cfg)
            mark = parse_optional_float(row.get("markPrice") or row.get("mark_price") or row.get("mid")) or 0.0
            index = parse_optional_float(row.get("indexPrice") or row.get("index_price") or mark) or 0.0
            oi = parse_optional_float(row.get("openInterestUsd") or row.get("open_interest_usd") or 0.0) or 0.0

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

        results = await asyncio.gather(*(_build_one(r) for r in rows))
        return [s for s in results if s is not None]
