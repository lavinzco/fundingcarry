"""Tests for RebalanceEngine hysteresis (OPEN / EXIT / SWITCH) and $5k sizing."""

from datetime import datetime, timedelta, timezone

from fundingcarry.config import load_config
from fundingcarry.core.rebalancer import RebalanceEngine
from fundingcarry.core.scanner import OpportunityScanner
from fundingcarry.models import PaperPosition, RebalanceActionType
from tests.test_scanner import _make_snap


def test_rebalancer_opens_and_respects_5k_caps():
    cfg = load_config("config/fees_and_limits.yaml")
    scanner = OpportunityScanner(cfg)
    rebalancer = RebalanceEngine(cfg)

    snaps = [
        _make_snap("bulk", "US500", apr=0.60, mid=6050.0, depth_usd=100_000.0),
        _make_snap("qfex", "US500", apr=0.00, mid=6050.0, depth_usd=80_000.0),
        _make_snap("ondo", "BRENT", apr=0.55, mid=73.5, depth_usd=60_000.0),
        _make_snap("qfex", "BRENT", apr=0.00, mid=73.5, depth_usd=60_000.0),
    ]
    opps = scanner.scan(snaps)
    snap_map = {(s.exchange, s.symbol): s for s in snaps}

    actions = rebalancer.evaluate([], opps, snap_map, now=datetime(2026, 12, 13, 12, 30, tzinfo=timezone.utc))
    opens = [a for a in actions if a.action == RebalanceActionType.OPEN]
    assert len(opens) == 2
    assert all(a.notional_usd <= cfg.portfolio.max_pair_notional_usd for a in opens)
    assert sum(2.0 * a.notional_usd for a in opens) <= cfg.portfolio.max_gross_notional_usd


def test_rebalancer_hysteresis_exit_on_negative_flip_and_sustained_low():
    cfg = load_config("config/fees_and_limits.yaml")
    rebalancer = RebalanceEngine(cfg)
    t0 = datetime(2026, 12, 13, 12, 10, tzinfo=timezone.utc)

    pos = PaperPosition(
        pair_id="ANT|bulk>arcus",
        symbol="ANT",
        short_exchange="bulk",
        long_exchange="arcus",
        notional_usd=1000.0,
        qty_base=80.0,
        short_entry_price=12.5,
        long_entry_price=12.5,
        opened_at=t0 - timedelta(hours=2),
    )

    # 1) Low carry (2% < 5% exit_apr) for only 5 minutes -> should HOLD (hysteresis)
    snaps_low = [
        _make_snap("bulk", "ANT", apr=0.06, mid=12.5),
        _make_snap("arcus", "ANT", apr=0.04, mid=12.5),
    ]
    snap_map_low = {(s.exchange, s.symbol): s for s in snaps_low}
    acts1 = rebalancer.evaluate([pos], [], snap_map_low, now=t0)
    assert acts1 == []
    assert pos.low_carry_since == t0

    acts2 = rebalancer.evaluate([pos], [], snap_map_low, now=t0 + timedelta(minutes=5))
    assert acts2 == []

    # 2) Sustained for 16 minutes (>= 15m) -> should CLOSE
    acts3 = rebalancer.evaluate([pos], [], snap_map_low, now=t0 + timedelta(minutes=16))
    assert len(acts3) == 1
    assert acts3[0].action == RebalanceActionType.CLOSE

    # 3) Negative carry flip -> immediate CLOSE regardless of timer
    pos.low_carry_since = None
    snaps_neg = [
        _make_snap("bulk", "ANT", apr=-0.40, mid=12.5),
        _make_snap("arcus", "ANT", apr=0.04, mid=12.5),
    ]
    snap_map_neg = {(s.exchange, s.symbol): s for s in snaps_neg}
    acts_neg = rebalancer.evaluate([pos], [], snap_map_neg, now=t0)
    assert len(acts_neg) == 1
    assert acts_neg[0].action == RebalanceActionType.CLOSE
    assert "negative_carry_flip" in acts_neg[0].reason
