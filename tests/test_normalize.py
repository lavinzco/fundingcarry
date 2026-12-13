"""Tests for symbol normalization, funding unit conversion, and hard validation rules."""

from fundingcarry.config import ExchangeConfig
from fundingcarry.models import MarketSnapshot, OrderBookLevel, OrderBookTop5
from fundingcarry.normalize import (
    check_mid_price_deviation,
    normalize_funding_rate,
    normalize_symbol,
    validate_snapshot,
)


def _book(exchange: str, symbol: str, bid: float, ask: float) -> OrderBookTop5:
    return OrderBookTop5(
        exchange=exchange,
        symbol=symbol,
        raw_symbol=f"{symbol}-USD",
        bids=(OrderBookLevel(price=bid, size=100.0),),
        asks=(OrderBookLevel(price=ask, size=100.0),),
    )


def test_normalize_symbol_strips_prefixes_and_suffixes():
    assert normalize_symbol("META-USD") == "META"
    assert normalize_symbol("io:META") == "META"
    assert normalize_symbol("KPEPE-PERP") == "KPEPE"
    assert normalize_symbol("1000PEPE-USDT") == "KPEPE"
    assert normalize_symbol("US500-USD") == "US500"
    assert normalize_symbol("US100_PERP") == "US100"
    assert normalize_symbol("BRENTOIL-USD") == "BRENT"


def test_funding_rate_unit_conversions():
    assert abs((normalize_funding_rate("lighter", 0.01) or 0.0) - 0.0001) < 1e-12
    assert abs((normalize_funding_rate("binance_usdm", 0.0008) or 0.0) - 0.0001) < 1e-12
    assert normalize_funding_rate("ondo", None) is None
    assert normalize_funding_rate("ondo", "") is None
    assert normalize_funding_rate("ondo", "NaN") is None


def test_mid_price_deviation_blocks_same_name_different_asset():
    # Coinbase META ($1.86) vs equity perp META ($646)
    ok, dev = check_mid_price_deviation(646.0, 1.86, max_deviation=0.01)
    assert not ok
    assert dev > 1.0

    # Valid cross-venue META pair ($646.0 vs $645.95)
    ok2, dev2 = check_mid_price_deviation(646.0, 645.95, max_deviation=0.01)
    assert ok2
    assert dev2 < 0.001


def test_ondo_null_funding_and_qfex_spread_guard():
    ondo_cfg = ExchangeConfig(name="ondo", require_valid_mark_index=True)
    snap_null = MarketSnapshot(
        exchange="ondo",
        symbol="SILVER",
        raw_symbol="SILVER-USD",
        funding_rate_1h=None,
        raw_funding_rate=None,
        settlement_interval_hours=1.0,
        next_funding_time=None,
        mark_price=31.2,
        index_price=31.2,
        open_interest_usd=100_000.0,
        orderbook=_book("ondo", "SILVER", 31.19, 31.21),
    )
    validated = validate_snapshot(snap_null, ondo_cfg)
    assert not validated.is_valid
    assert "null_funding_rate" in validated.invalid_reason

    qfex_cfg = ExchangeConfig(name="qfex", max_spread_bps=15.0)
    # 50 bps spread should fail QFEX spread guard
    snap_wide = MarketSnapshot(
        exchange="qfex",
        symbol="META",
        raw_symbol="META-USD",
        funding_rate_1h=0.0,
        raw_funding_rate=0.0,
        settlement_interval_hours=1.0,
        next_funding_time=None,
        mark_price=646.0,
        index_price=646.0,
        open_interest_usd=100_000.0,
        orderbook=_book("qfex", "META", 644.4, 647.6),
    )
    validated_wide = validate_snapshot(snap_wide, qfex_cfg)
    assert not validated_wide.is_valid
    assert "spread_exceeds" in validated_wide.invalid_reason
