"""Tests for PaperBroker dual-leg simulation, funding accrual, and SQLite persistence."""

from datetime import datetime, timedelta, timezone

from fundingcarry.config import load_config
from fundingcarry.core.paper_broker import PaperBroker
from fundingcarry.models import RebalanceAction, RebalanceActionType
from fundingcarry.storage import Storage
from tests.test_scanner import _make_snap


def test_paper_broker_open_accrue_close_and_persist(tmp_path):
    cfg = load_config("config/fees_and_limits.yaml")
    db_file = tmp_path / "test_paper.db"
    storage = Storage(db_file)
    broker = PaperBroker(cfg, storage=storage)

    t0 = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
    snaps = [
        _make_snap("bulk", "META", apr=0.365, mid=646.0, spread_bps=1.0, depth_usd=80_000.0),
        _make_snap("qfex", "META", apr=0.000, mid=646.0, spread_bps=1.0, depth_usd=60_000.0),
    ]
    snap_map = {(s.exchange, s.symbol): s for s in snaps}

    action = RebalanceAction(
        action=RebalanceActionType.OPEN,
        target_pair_id="META|bulk>qfex",
        symbol="META",
        short_exchange="bulk",
        long_exchange="qfex",
        notional_usd=1000.0,
        reason="test_open",
        expected_apr=0.365,
    )
    pos = broker.open_pair(action, snap_map, now=t0)
    assert pos is not None
    assert pos.entry_fee_usd > 0
    assert pos.entry_slippage_usd > 0

    # Initialize mark timestamp at t0, then advance 24 hours (0.1% daily carry = $1.00 on $1000)
    broker.mark_to_market(snap_map, now=t0)
    attr = broker.mark_to_market(snap_map, now=t0 + timedelta(hours=24))
    assert abs(attr.funding_earned_usd - 1.0) < 0.01
    assert attr.open_pairs == 1

    # Verify SQLite reload restores open position
    broker2 = PaperBroker(cfg, storage=storage)
    assert "META|bulk>qfex" in broker2.positions
    assert abs(broker2.positions["META|bulk>qfex"].accrued_funding_usd - 1.0) < 0.01

    closed = broker.close_pair("META|bulk>qfex", "test_close", snap_map, now=t0 + timedelta(hours=24))
    assert closed is not None
    assert closed.status == "CLOSED"
    assert len(broker.positions) == 0
    storage.close()
