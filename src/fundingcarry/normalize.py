"""Hard data cleaning, symbol normalization, and funding unit conversion rules."""

from __future__ import annotations

import math
import re
from typing import Any, Optional

from fundingcarry.config import ExchangeConfig
from fundingcarry.models import MarketSnapshot

# Known exchange-specific symbol aliases -> canonical symbol
SYMBOL_ALIASES: dict[str, str] = {
    "1000PEPE": "KPEPE",
    "PEPE1000": "KPEPE",
    "SPX500": "US500",
    "SP500": "US500",
    "SPY": "US500",
    "NDX100": "US100",
    "NAS100": "US100",
    "BRENTOIL": "BRENT",
    "UKOIL": "BRENT",
    "XAU": "GOLD",
    "XAUUSD": "GOLD",
}

# Venues blocked from automated trading/paper-opening by hard Section 2.3 rules
HARD_BLOCKED_VENUES: set[str] = {"risex"}

_PREFIX_RE = re.compile(r"^[a-zA-Z0-9_-]+:")
_SUFFIX_PATTERNS = (
    "-USD-PERP",
    "-USDT-PERP",
    "-USDC-PERP",
    "_USD_PERP",
    "_USDT_PERP",
    "_USDC_PERP",
    "-PERP",
    "_PERP",
    "/PERP",
    "-USDT",
    "-USDC",
    "-USD",
    "_USDT",
    "_USDC",
    "_USD",
    "/USDT",
    "/USDC",
    "/USD",
    "PERP",
)


def normalize_symbol(raw_symbol: str) -> str:
    """Normalize exchange-native symbol to a canonical uppercase base ticker.

    Examples:
        'META-USD'      -> 'META'
        'io:META'       -> 'META'
        'KPEPE-PERP'    -> 'KPEPE'
        '1000PEPE-USDT' -> 'KPEPE'
        'US500-USD'     -> 'US500'
    """
    if not raw_symbol:
        return ""
    s = raw_symbol.strip()
    # Strip HIP-3 / dex namespace prefixes like "io:META" or "entropy:US500"
    if ":" in s:
        s = _PREFIX_RE.sub("", s)
    s = s.upper().strip()

    # Strip known quote / perp suffixes iteratively
    changed = True
    while changed:
        changed = False
        for suffix in _SUFFIX_PATTERNS:
            if s.endswith(suffix) and len(s) > len(suffix):
                s = s[: -len(suffix)]
                changed = True
                break

    # Handle concatenated quote suffixes like BTCUSDT / ETHUSDC (but preserve US500/US100)
    for concat_suffix in ("USDT", "USDC"):
        if s.endswith(concat_suffix) and len(s) > len(concat_suffix) + 1:
            s = s[: -len(concat_suffix)]
            break

    s = s.strip("-_/")
    return SYMBOL_ALIASES.get(s, s)


def parse_optional_float(val: Any) -> Optional[float]:
    """Safely parse a float, returning None for null/empty/NaN/inf."""
    if val is None or val == "":
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if math.isnan(num) or math.isinf(num):
        return None
    return num


def normalize_funding_rate(
    exchange: str,
    raw_rate: Any,
    cfg: Optional[ExchangeConfig] = None,
) -> Optional[float]:
    """Convert a venue's raw funding rate to hourly decimal.

    Hard rules (Section 2.3):
    - lighter: raw / 100.0
    - binance_usdm: raw / 8.0
    - Others: raw / cfg.funding_unit_divisor (and / settlement_interval_hours if configured)
    - Returns None if raw_rate is null/NaN/inf.
    """
    val = parse_optional_float(raw_rate)
    if val is None:
        return None

    ex = exchange.lower()
    if ex == "lighter":
        return val / 100.0
    if ex == "binance_usdm":
        return val / 8.0

    divisor = cfg.funding_unit_divisor if cfg and cfg.funding_unit_divisor > 0 else 1.0
    return val / divisor


def check_mid_price_deviation(
    mid_a: float,
    mid_b: float,
    max_deviation: float = 0.01,
) -> tuple[bool, float]:
    """Verify abs(mid_A / mid_B - 1) < max_deviation to block same-name different-asset pairs."""
    if mid_a <= 0 or mid_b <= 0:
        return False, float("inf")
    dev = abs(mid_a / mid_b - 1.0)
    return dev < max_deviation, dev


def validate_snapshot(snapshot: MarketSnapshot, cfg: ExchangeConfig) -> MarketSnapshot:
    """Apply venue-specific hard validation rules to a MarketSnapshot."""
    reasons: list[str] = []

    if snapshot.exchange.lower() in HARD_BLOCKED_VENUES:
        reasons.append(f"venue_blocked:{snapshot.exchange}")

    if snapshot.funding_rate_1h is None:
        reasons.append("null_funding_rate")

    if snapshot.mid_price <= 0:
        reasons.append("invalid_mid_price")

    if cfg.require_valid_mark_index:
        if snapshot.mark_price <= 0 or snapshot.index_price <= 0:
            reasons.append("invalid_mark_or_index")

    if snapshot.orderbook is None or snapshot.orderbook.mid_price <= 0:
        reasons.append("missing_orderbook")
    elif cfg.max_spread_bps is not None and snapshot.orderbook.spread_bps > cfg.max_spread_bps:
        reasons.append(f"spread_exceeds_{cfg.max_spread_bps:.1f}bps")

    # Sanity guard for unverified venues like txflow: flag absurd hourly rates (> 5% per hour)
    if snapshot.funding_rate_1h is not None and abs(snapshot.funding_rate_1h) > 0.05:
        reasons.append("anomalous_funding_magnitude")

    if not reasons:
        return snapshot

    return MarketSnapshot(
        exchange=snapshot.exchange,
        symbol=snapshot.symbol,
        raw_symbol=snapshot.raw_symbol,
        funding_rate_1h=snapshot.funding_rate_1h,
        raw_funding_rate=snapshot.raw_funding_rate,
        settlement_interval_hours=snapshot.settlement_interval_hours,
        next_funding_time=snapshot.next_funding_time,
        mark_price=snapshot.mark_price,
        index_price=snapshot.index_price,
        open_interest_usd=snapshot.open_interest_usd,
        orderbook=snapshot.orderbook,
        timestamp=snapshot.timestamp,
        unit_verified=cfg.unit_verified,
        is_valid=False,
        invalid_reason=",".join(reasons),
    )
