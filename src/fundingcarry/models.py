"""Core domain models for market data, opportunities, paper trading, and risk."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Optional


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class OrderBookLevel:
    price: float
    size: float  # In base asset units

    @property
    def notional_usd(self) -> float:
        return self.price * self.size


@dataclass(frozen=True)
class OrderBookTop5:
    exchange: str
    symbol: str
    raw_symbol: str
    bids: tuple[OrderBookLevel, ...]  # Descending by price, up to 5 levels
    asks: tuple[OrderBookLevel, ...]  # Ascending by price, up to 5 levels
    timestamp: datetime = field(default_factory=utc_now)

    @property
    def best_bid(self) -> float:
        return self.bids[0].price if self.bids else 0.0

    @property
    def best_ask(self) -> float:
        return self.asks[0].price if self.asks else 0.0

    @property
    def mid_price(self) -> float:
        if self.best_bid > 0 and self.best_ask > 0:
            return (self.best_bid + self.best_ask) / 2.0
        return 0.0

    @property
    def spread_bps(self) -> float:
        mid = self.mid_price
        if mid <= 0:
            return float("inf")
        return ((self.best_ask - self.best_bid) / mid) * 10_000.0

    @property
    def bid_depth_top5_usd(self) -> float:
        return sum(lvl.notional_usd for lvl in self.bids[:5])

    @property
    def ask_depth_top5_usd(self) -> float:
        return sum(lvl.notional_usd for lvl in self.asks[:5])

    @property
    def min_side_depth_top5_usd(self) -> float:
        return min(self.bid_depth_top5_usd, self.ask_depth_top5_usd)

    def estimate_vwap_slippage_bps(self, side: str, notional_usd: float) -> float:
        """Estimate one-way VWAP execution slippage (bps) relative to mid_price.

        side='buy' consumes asks; side='sell' consumes bids.
        Returns inf if the top-5 book cannot fill the requested notional.
        """
        mid = self.mid_price
        if mid <= 0 or notional_usd <= 0:
            return float("inf")
        levels = self.asks[:5] if side.lower() == "buy" else self.bids[:5]
        remaining_usd = notional_usd
        total_base = 0.0
        for lvl in levels:
            if lvl.price <= 0 or lvl.size <= 0:
                continue
            lvl_usd = lvl.notional_usd
            take_usd = min(remaining_usd, lvl_usd)
            total_base += take_usd / lvl.price
            remaining_usd -= take_usd
            if remaining_usd <= 1e-6:
                break
        if remaining_usd > 1e-6 or total_base <= 0:
            return float("inf")
        vwap = notional_usd / total_base
        if side.lower() == "buy":
            return max(0.0, ((vwap - mid) / mid) * 10_000.0)
        return max(0.0, ((mid - vwap) / mid) * 10_000.0)


@dataclass(frozen=True)
class MarketSnapshot:
    exchange: str
    symbol: str                          # Normalized canonical symbol (e.g. "META", "KPEPE", "US500")
    raw_symbol: str                      # Exchange native symbol (e.g. "META-USD", "io:META")
    funding_rate_1h: Optional[float]     # Normalized hourly decimal (None if missing/invalid)
    raw_funding_rate: Optional[float]    # Raw value from exchange before unit normalization
    settlement_interval_hours: float     # 1.0, 4.0, 8.0
    next_funding_time: Optional[datetime]
    mark_price: float
    index_price: float
    open_interest_usd: float
    orderbook: Optional[OrderBookTop5]
    timestamp: datetime = field(default_factory=utc_now)
    unit_verified: bool = True
    is_valid: bool = True
    invalid_reason: str = ""

    @property
    def mid_price(self) -> float:
        if self.orderbook and self.orderbook.mid_price > 0:
            return self.orderbook.mid_price
        return self.mark_price

    @property
    def basis_bps(self) -> float:
        if self.index_price <= 0 or self.mark_price <= 0:
            return 0.0
        return ((self.mark_price - self.index_price) / self.index_price) * 10_000.0


@dataclass(frozen=True)
class Opportunity:
    symbol: str
    short_exchange: str
    long_exchange: str
    short_rate_1h: float
    long_rate_1h: float
    gross_rate_1h: float
    gross_apr: float
    net_apr_30d: float                   # Annualized carry after amortizing RT cost over 30 days
    rt_cost_bps: float                   # Round-trip entry+exit friction in bps
    entry_slippage_bps: float
    fee_rt_bps: float
    spread_sum_bps: float
    payback_days: float
    bottleneck_top5_usd: float
    mid_price_dev: float                 # abs(mid_short / mid_long - 1)
    short_mid: float
    long_mid: float
    short_basis_bps: float
    long_basis_bps: float
    rolling_mean_apr: float
    positive_ratio: float                # Fraction of rolling samples with positive carry
    tradable: bool                       # False if either venue is observe-only (e.g. txflow)
    rejection_reason: str = ""
    timestamp: datetime = field(default_factory=utc_now)

    @property
    def pair_id(self) -> str:
        return f"{self.symbol}|{self.short_exchange}>{self.long_exchange}"


class RebalanceActionType(str, Enum):
    OPEN = "OPEN"
    CLOSE = "CLOSE"
    SWITCH = "SWITCH"
    HOLD = "HOLD"


@dataclass(frozen=True)
class RebalanceAction:
    action: RebalanceActionType
    target_pair_id: str
    symbol: str
    short_exchange: str
    long_exchange: str
    notional_usd: float
    reason: str
    close_pair_id: Optional[str] = None
    expected_apr: float = 0.0
    payback_days: float = 0.0


@dataclass
class PaperPosition:
    pair_id: str
    symbol: str
    short_exchange: str
    long_exchange: str
    notional_usd: float                  # Per-leg notional USD
    qty_base: float                      # Base units (short = -qty_base, long = +qty_base)
    short_entry_price: float
    long_entry_price: float
    opened_at: datetime
    entry_fee_usd: float = 0.0
    entry_slippage_usd: float = 0.0
    accrued_funding_usd: float = 0.0
    basis_mtm_usd: float = 0.0
    last_short_price: float = 0.0
    last_long_price: float = 0.0
    last_gross_apr: float = 0.0
    low_carry_since: Optional[datetime] = None
    status: str = "OPEN"                 # OPEN / CLOSED
    closed_at: Optional[datetime] = None
    exit_fee_usd: float = 0.0
    exit_slippage_usd: float = 0.0

    @property
    def total_fees_usd(self) -> float:
        return self.entry_fee_usd + self.exit_fee_usd

    @property
    def total_slippage_usd(self) -> float:
        return self.entry_slippage_usd + self.exit_slippage_usd

    @property
    def net_pnl_usd(self) -> float:
        return (
            self.accrued_funding_usd
            + self.basis_mtm_usd
            - self.total_fees_usd
            - self.total_slippage_usd
        )


@dataclass(frozen=True)
class VenueHealth:
    exchange: str
    ok: bool
    enabled_for_trading: bool
    unit_verified: bool
    markets_count: int
    valid_markets_count: int
    latency_ms: float
    last_update: Optional[datetime]
    error: str = ""


@dataclass(frozen=True)
class RiskAlert:
    severity: str                        # INFO / WARN / CRITICAL
    code: str
    message: str
    timestamp: datetime = field(default_factory=utc_now)


@dataclass(frozen=True)
class PnLAttribution:
    timestamp: datetime
    equity_usd: float
    funding_earned_usd: float
    basis_mtm_usd: float
    fees_paid_usd: float
    slippage_usd: float
    net_pnl_usd: float
    gross_notional_usd: float
    open_pairs: int
