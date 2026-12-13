"""Tests for OpportunityScanner calculations and filters."""

from fundingcarry.config import load_config
from fundingcarry.core.scanner import OpportunityScanner
from fundingcarry.models import MarketSnapshot, OrderBookLevel, OrderBookTop5


def _make_snap(
    exchange: str,
    symbol: str,
    apr: float,
    mid: float,
    spread_bps: float = 2.0,
    depth_usd: float = 50_000.0,
    unit_verified: bool = True,
) -> MarketSnapshot:
    half = mid * (spread_bps / 20_000.0)
    bids = (OrderBookLevel(price=mid - half, size=depth_usd / (mid - half)),)
    asks = (OrderBookLevel(price=mid + half, size=depth_usd / (mid + half)),)
    ob = OrderBookTop5(
        exchange=exchange,
        symbol=symbol,
        raw_symbol=f"{symbol}-USD",
        bids=bids,
        asks=asks,
    )
    rate_1h = apr / (24.0 * 365.0)
    return MarketSnapshot(
        exchange=exchange,
        symbol=symbol,
        raw_symbol=f"{symbol}-USD",
        funding_rate_1h=rate_1h,
        raw_funding_rate=rate_1h,
        settlement_interval_hours=1.0,
        next_funding_time=None,
        mark_price=mid,
        index_price=mid,
        open_interest_usd=1_000_000.0,
        orderbook=ob,
        unit_verified=unit_verified,
    )


def test_scanner_scores_valid_meta_pair_and_blocks_txflow():
    cfg = load_config("config/fees_and_limits.yaml")
    scanner = OpportunityScanner(cfg)

    snaps = [
        _make_snap("bulk", "META", apr=0.40, mid=646.0, spread_bps=1.2, depth_usd=80_000.0),
        _make_snap("qfex", "META", apr=0.00, mid=645.95, spread_bps=1.4, depth_usd=50_000.0),
        _make_snap("txflow", "META", apr=5.00, mid=646.0, spread_bps=3.0, depth_usd=30_000.0, unit_verified=False),
    ]
    opps = scanner.scan(snaps)
    by_id = {o.pair_id: o for o in opps}

    meta_bq = by_id["META|bulk>qfex"]
    assert meta_bq.tradable is True
    assert abs(meta_bq.gross_apr - 0.40) < 1e-6
    # BULK TradFi (1.5 bps) + QFEX single-stock (10.0 bps) => 23.0 bps round-trip fees
    assert abs(meta_bq.fee_rt_bps - 23.0) < 1e-6
    assert 2.0 < meta_bq.payback_days < 2.5
    assert meta_bq.bottleneck_top5_usd >= 49_000.0

    # txflow must NOT be tradable even with huge apparent APR
    meta_tq = by_id["META|txflow>qfex"]
    assert meta_tq.tradable is False
    assert "observe_only_venue" in meta_tq.rejection_reason


def test_scanner_filters_mid_price_mismatch():
    cfg = load_config("config/fees_and_limits.yaml")
    scanner = OpportunityScanner(cfg)

    snaps = [
        _make_snap("bulk", "META", apr=0.40, mid=646.0),
        _make_snap("arcus", "META", apr=0.00, mid=1.86),  # Different asset!
    ]
    opps = scanner.scan(snaps)
    assert len(opps) == 0
