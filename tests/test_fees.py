"""Tests for official category-differentiated fee schedules across all 6 venues."""

from dataclasses import replace

from fundingcarry.config import load_config


def test_official_base_tier_fees_by_category():
    cfg = load_config("config/fees_and_limits.yaml")

    # BULK (Growth Mode): Crypto 0 / 3.5 bps; TradFi 0 / 1.5 bps
    assert cfg.get_fee_bps("bulk", "KPEPE", is_maker=True) == 0.0
    assert cfg.get_fee_bps("bulk", "KPEPE", is_maker=False) == 3.5
    assert cfg.get_fee_bps("bulk", "META", is_maker=True) == 0.0
    assert cfg.get_fee_bps("bulk", "META", is_maker=False) == 1.5
    assert cfg.get_fee_bps("bulk", "US500", is_maker=False) == 1.5

    # Ondo Perps: Standard Perp 2 / 5 bps; Private Markets (OPAIPON) 25 / 50 bps
    assert cfg.get_fee_bps("ondo", "BRENT", is_maker=True) == 2.0
    assert cfg.get_fee_bps("ondo", "BRENT", is_maker=False) == 5.0
    assert cfg.get_fee_bps("ondo", "OPAIPON", is_maker=True) == 25.0
    assert cfg.get_fee_bps("ondo", "OPAIPON", is_maker=False) == 50.0

    # QFEX: Commodity/Index 2 / 5 bps; Single-Stock 5 / 10 bps
    assert cfg.get_fee_bps("qfex", "US500", is_maker=True) == 2.0
    assert cfg.get_fee_bps("qfex", "US500", is_maker=False) == 5.0
    assert cfg.get_fee_bps("qfex", "BRENT", is_maker=False) == 5.0
    assert cfg.get_fee_bps("qfex", "META", is_maker=True) == 5.0
    assert cfg.get_fee_bps("qfex", "META", is_maker=False) == 10.0

    # Arcus: Crypto 1.5 / 4.5 bps; RWA 0 / 2.25 bps
    assert cfg.get_fee_bps("arcus", "KPEPE", is_maker=True) == 1.5
    assert cfg.get_fee_bps("arcus", "KPEPE", is_maker=False) == 4.5
    assert cfg.get_fee_bps("arcus", "US100", is_maker=True) == 0.0
    assert cfg.get_fee_bps("arcus", "US100", is_maker=False) == 2.25

    # TxFlow: Perp 1.5 / 4.5 bps
    assert cfg.get_fee_bps("txflow", "KPEPE", is_maker=True) == 1.5
    assert cfg.get_fee_bps("txflow", "KPEPE", is_maker=False) == 4.5

    # Entropy (HIP-3 API): Growth ON 0.3 / 0.9 bps; Pre-listing Growth OFF 3.0 / 9.0 bps
    assert cfg.get_fee_bps("entropy", "US500", is_maker=True) == 0.3
    assert cfg.get_fee_bps("entropy", "US500", is_maker=False) == 0.9
    assert cfg.get_fee_bps("entropy", "MONAD", is_maker=True) == 3.0
    assert cfg.get_fee_bps("entropy", "MONAD", is_maker=False) == 9.0


def test_referral_discount_applies_selectively():
    cfg = load_config("config/fees_and_limits.yaml")
    # QFEX 10% referral refund -> 10.0 bps single-stock becomes 9.0 bps
    qfex_ref = replace(cfg.exchanges["qfex"], referral_discount_pct=0.10)
    assert abs(qfex_ref.fee_bps_for_category("equity", is_maker=False) - 9.0) < 1e-9

    # Ondo 5% referral discount applies to standard perp, NOT to private_market
    ondo_ref = replace(cfg.exchanges["ondo"], referral_discount_pct=0.05)
    assert abs(ondo_ref.fee_bps_for_category("commodity", is_maker=False) - 4.75) < 1e-9
    assert ondo_ref.fee_bps_for_category("private_market", is_maker=False) == 50.0
