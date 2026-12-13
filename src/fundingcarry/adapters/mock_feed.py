"""Synthetic multi-venue market simulator for offline testing & --mode demo.

Reproduces key empirical patterns from the 2026-11-28 ~ 2026-12-12 recordings:
- META (short bulk / long qfex): ~32% APR, ultra-tight 1.5 bps combined spread
- BRENT (short ondo / long qfex): ~55% APR, deep top-5 book (~$55k)
- US500 / US100 (short bulk / long entropy or qfex): ~45%-65% APR rotating RWA carry
- KPEPE (short arcus / long entropy): ~38% APR
- ANT (dynamic regime flip): flips from +30% APR to -45% APR mid-run to test hysteresis exit
- Ondo null funding row (SILVER) & TxFlow anomalous magnitude row (to verify hard guards)
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass
from typing import Optional

from fundingcarry.adapters.base import BaseExchangeAdapter, next_top_of_hour
from fundingcarry.config import ExchangeConfig
from fundingcarry.models import MarketSnapshot, OrderBookLevel, OrderBookTop5, utc_now


@dataclass
class _SimAsset:
    symbol: str
    raw_symbol: str
    base_price: float
    base_apr: float            # Annualized funding rate
    spread_bps: float
    depth_top5_usd: float
    oi_usd: float
    null_funding: bool = False
    flip_cycle: bool = False   # Oscillates to simulate funding regime flip


# Venue-specific market universe modeled after real recordings
_SIM_UNIVERSE: dict[str, list[_SimAsset]] = {
    "bulk": [
        _SimAsset("META", "META-USD", 646.0, 0.34, 1.1, 85_000.0, 2_400_000.0),
        _SimAsset("US500", "US500-USD", 6050.0, 0.58, 0.9, 115_000.0, 5_100_000.0),
        _SimAsset("US100", "US100-USD", 21400.0, 0.52, 1.2, 92_000.0, 3_800_000.0),
        _SimAsset("SKHYNIX", "SKHYNIX-USD", 182.0, 0.78, 1.8, 52_000.0, 950_000.0),
        _SimAsset("ANT", "ANT-USD", 12.40, 0.32, 2.5, 24_000.0, 420_000.0, flip_cycle=True),
    ],
    "ondo": [
        _SimAsset("BRENT", "BRENT-USD", 73.50, 0.56, 3.2, 62_000.0, 1_800_000.0),
        _SimAsset("META", "META-USD", 646.1, 0.29, 3.8, 42_000.0, 1_100_000.0),
        _SimAsset("US500", "US500-USD", 6050.5, 0.22, 3.0, 54_000.0, 2_200_000.0),
        _SimAsset("SILVER", "SILVER-USD", 31.20, 0.0, 4.0, 30_000.0, 500_000.0, null_funding=True),
    ],
    "qfex": [
        _SimAsset("META", "META-USD", 645.95, 0.01, 1.4, 48_000.0, 1_500_000.0),
        _SimAsset("BRENT", "BRENT-USD", 73.49, 0.00, 2.2, 58_000.0, 1_900_000.0),
        _SimAsset("US500", "US500-USD", 6049.8, 0.02, 1.5, 76_000.0, 3_200_000.0),
        _SimAsset("US100", "US100-USD", 21398.0, 0.00, 1.8, 65_000.0, 2_700_000.0),
        _SimAsset("SKHYNIX", "SKHYNIX-USD", 181.98, 0.04, 2.1, 35_000.0, 620_000.0),
    ],
    "arcus": [
        _SimAsset("KPEPE", "KPEPE-PERP", 0.0215, 0.44, 6.5, 66_000.0, 1_750_000.0),
        _SimAsset("ADA", "ADA-PERP", 1.08, 0.04, 5.2, 38_000.0, 1_200_000.0),
        _SimAsset("US100", "US100-PERP", 21401.0, 0.14, 2.9, 44_000.0, 1_600_000.0),
        _SimAsset("ANT", "ANT-PERP", 12.405, 0.04, 3.0, 28_000.0, 380_000.0),
    ],
    "txflow": [
        # Anomalous magnitude / unverified unit (must be blocked from trading!)
        _SimAsset("META", "META", 646.0, 8.50, 4.0, 25_000.0, 300_000.0),
        _SimAsset("KPEPE", "KPEPE", 0.0215, 12.0, 6.0, 18_000.0, 210_000.0),
    ],
    "entropy": [
        _SimAsset("KPEPE", "io:KPEPE", 0.02151, 0.05, 5.8, 61_000.0, 1_400_000.0),
        _SimAsset("ADA", "io:ADA", 1.0804, 0.36, 4.8, 32_000.0, 980_000.0),
        _SimAsset("US500", "io:US500", 6050.2, -0.04, 2.0, 58_000.0, 2_100_000.0),
        _SimAsset("SKHYNIX", "io:SKHYNIX", 182.03, 0.06, 2.4, 41_000.0, 740_000.0),
    ],
}


def _make_book(
    exchange: str,
    symbol: str,
    raw_symbol: str,
    mid: float,
    spread_bps: float,
    depth_top5_usd: float,
) -> OrderBookTop5:
    half_spread = mid * (spread_bps / 20_000.0)
    step = mid * (max(spread_bps, 0.8) / 10_000.0)
    weights = (0.14, 0.18, 0.21, 0.23, 0.24)
    bids = []
    asks = []
    for i, w in enumerate(weights):
        b_px = mid - half_spread - i * step
        a_px = mid + half_spread + i * step
        usd = depth_top5_usd * w
        bids.append(OrderBookLevel(price=b_px, size=usd / b_px))
        asks.append(OrderBookLevel(price=a_px, size=usd / a_px))
    return OrderBookTop5(
        exchange=exchange,
        symbol=symbol,
        raw_symbol=raw_symbol,
        bids=tuple(bids),
        asks=tuple(asks),
        timestamp=utc_now(),
    )


class MockExchangeAdapter(BaseExchangeAdapter):
    """Deterministic-plus-jitter simulator for Phase 1 demo & verification."""

    def __init__(self, cfg: ExchangeConfig, seed: int = 42) -> None:
        super().__init__(cfg)
        self._rng = random.Random(seed + sum(ord(c) for c in cfg.name))
        self._tick = 0

    async def get_orderbook_top5(self, raw_symbol: str) -> Optional[OrderBookTop5]:
        return None

    async def get_funding_rates(self) -> list[MarketSnapshot]:
        self._tick += 1
        assets = _SIM_UNIVERSE.get(self.name, [])
        snaps: list[MarketSnapshot] = []
        for a in assets:
            # Gentle synchronized drift + small venue noise (< 15 bps)
            drift = 1.0 + 0.0005 * math.sin(self._tick * 0.25) + self._rng.uniform(-0.0003, 0.0003)
            mid = a.base_price * drift
            mark = mid * (1.0 + self._rng.uniform(-0.0004, 0.0004))
            index = mid

            if a.null_funding:
                rate_1h = None
                raw_rate = None
            else:
                apr = a.base_apr + self._rng.uniform(-0.03, 0.03)
                if a.flip_cycle and self._tick >= 6:
                    apr = -0.42 + self._rng.uniform(-0.03, 0.03)
                rate_1h = apr / (24.0 * 365.0)
                raw_rate = rate_1h

            spread = max(0.5, a.spread_bps * self._rng.uniform(0.85, 1.20))
            depth = a.depth_top5_usd * self._rng.uniform(0.85, 1.15)
            ob = _make_book(self.name, a.symbol, a.raw_symbol, mid, spread, depth)

            snaps.append(
                MarketSnapshot(
                    exchange=self.name,
                    symbol=a.symbol,
                    raw_symbol=a.raw_symbol,
                    funding_rate_1h=rate_1h,
                    raw_funding_rate=raw_rate,
                    settlement_interval_hours=self.cfg.settlement_interval_hours,
                    next_funding_time=next_top_of_hour(self.cfg.settlement_interval_hours),
                    mark_price=mark,
                    index_price=index,
                    open_interest_usd=a.oi_usd,
                    orderbook=ob,
                    timestamp=utc_now(),
                    unit_verified=self.cfg.unit_verified,
                )
            )
        return snaps
