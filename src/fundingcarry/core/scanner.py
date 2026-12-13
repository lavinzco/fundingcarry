"""Cross-venue Funding Carry Opportunity Scanner."""

from __future__ import annotations

from collections import defaultdict, deque
from typing import Iterable

from fundingcarry.config import AppConfig
from fundingcarry.models import MarketSnapshot, Opportunity, utc_now
from fundingcarry.normalize import check_mid_price_deviation

HOURS_PER_YEAR = 24.0 * 365.0


class OpportunityScanner:
    """Scores all valid (symbol, short_exchange, long_exchange) pairs."""

    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg
        self._history: dict[str, deque[float]] = defaultdict(
            lambda: deque(maxlen=max(cfg.scanner.rolling_window_samples, 1))
        )

    def scan(self, snapshots: Iterable[MarketSnapshot]) -> list[Opportunity]:
        by_symbol: dict[str, list[MarketSnapshot]] = defaultdict(list)
        for snap in snapshots:
            if snap.is_valid and snap.funding_rate_1h is not None and snap.orderbook is not None:
                by_symbol[snap.symbol].append(snap)

        opportunities: list[Opportunity] = []
        clip_usd = self.cfg.portfolio.clip_usd
        sc = self.cfg.scanner

        for symbol, venue_snaps in by_symbol.items():
            if len(venue_snaps) < 2:
                continue

            for short_s in venue_snaps:
                for long_s in venue_snaps:
                    if short_s.exchange == long_s.exchange:
                        continue
                    assert short_s.funding_rate_1h is not None
                    assert long_s.funding_rate_1h is not None
                    assert short_s.orderbook is not None
                    assert long_s.orderbook is not None

                    gross_rate_1h = short_s.funding_rate_1h - long_s.funding_rate_1h
                    if gross_rate_1h <= 0:
                        # Only evaluate the positive-carry orientation for each pair
                        continue

                    mid_ok, mid_dev = check_mid_price_deviation(
                        short_s.mid_price, long_s.mid_price, sc.max_mid_price_deviation
                    )
                    if not mid_ok:
                        # Hard Section 2.3 rule: block same-name different-asset pairs immediately
                        continue

                    short_cfg = self.cfg.exchanges.get(short_s.exchange)
                    long_cfg = self.cfg.exchanges.get(long_s.exchange)
                    short_taker = self.cfg.get_fee_bps(short_s.exchange, symbol, is_maker=False)
                    long_taker = self.cfg.get_fee_bps(long_s.exchange, symbol, is_maker=False)

                    # Entry: sell short venue bids, buy long venue asks
                    entry_slip = (
                        short_s.orderbook.estimate_vwap_slippage_bps("sell", clip_usd)
                        + long_s.orderbook.estimate_vwap_slippage_bps("buy", clip_usd)
                    )
                    # Exit: buy short venue asks, sell long venue bids
                    exit_slip = (
                        short_s.orderbook.estimate_vwap_slippage_bps("buy", clip_usd)
                        + long_s.orderbook.estimate_vwap_slippage_bps("sell", clip_usd)
                    )
                    fee_rt_bps = 2.0 * (short_taker + long_taker)
                    rt_cost_bps = entry_slip + exit_slip + fee_rt_bps
                    spread_sum_bps = short_s.orderbook.spread_bps + long_s.orderbook.spread_bps

                    gross_apr = gross_rate_1h * HOURS_PER_YEAR
                    daily_carry_bps = gross_rate_1h * 24.0 * 10_000.0
                    payback_days = (
                        rt_cost_bps / daily_carry_bps if daily_carry_bps > 0 else float("inf")
                    )
                    # Net APR assuming 30-day holding amortization of round-trip friction
                    net_apr_30d = gross_apr - (rt_cost_bps / 10_000.0) * (365.0 / 30.0)

                    bottleneck_depth = min(
                        short_s.orderbook.bid_depth_top5_usd,
                        long_s.orderbook.ask_depth_top5_usd,
                    )

                    pair_id = f"{symbol}|{short_s.exchange}>{long_s.exchange}"
                    hist = self._history[pair_id]
                    hist.append(gross_apr)
                    rolling_mean = sum(hist) / len(hist)
                    pos_ratio = sum(1 for x in hist if x > 0) / len(hist)

                    short_tradable = bool(
                        short_cfg and short_cfg.enabled_for_trading and short_s.unit_verified
                    )
                    long_tradable = bool(
                        long_cfg and long_cfg.enabled_for_trading and long_s.unit_verified
                    )

                    reject_reasons: list[str] = []
                    if not (short_tradable and long_tradable):
                        reject_reasons.append("observe_only_venue")
                    if bottleneck_depth < sc.min_bottleneck_top5_usd:
                        reject_reasons.append("low_depth")
                    if rt_cost_bps > sc.max_rt_cost_bps:
                        reject_reasons.append("high_rt_cost")
                    if payback_days > sc.max_payback_days:
                        reject_reasons.append("slow_payback")
                    if (
                        abs(short_s.basis_bps) / 10_000.0 > sc.max_basis_deviation
                        or abs(long_s.basis_bps) / 10_000.0 > sc.max_basis_deviation
                    ):
                        reject_reasons.append("wide_basis")

                    tradable = len(reject_reasons) == 0

                    opportunities.append(
                        Opportunity(
                            symbol=symbol,
                            short_exchange=short_s.exchange,
                            long_exchange=long_s.exchange,
                            short_rate_1h=short_s.funding_rate_1h,
                            long_rate_1h=long_s.funding_rate_1h,
                            gross_rate_1h=gross_rate_1h,
                            gross_apr=gross_apr,
                            net_apr_30d=net_apr_30d,
                            rt_cost_bps=rt_cost_bps,
                            entry_slippage_bps=entry_slip,
                            fee_rt_bps=fee_rt_bps,
                            spread_sum_bps=spread_sum_bps,
                            payback_days=payback_days,
                            bottleneck_top5_usd=bottleneck_depth,
                            mid_price_dev=mid_dev,
                            short_mid=short_s.mid_price,
                            long_mid=long_s.mid_price,
                            short_basis_bps=short_s.basis_bps,
                            long_basis_bps=long_s.basis_bps,
                            rolling_mean_apr=rolling_mean,
                            positive_ratio=pos_ratio,
                            tradable=tradable,
                            rejection_reason=",".join(reject_reasons),
                            timestamp=utc_now(),
                        )
                    )

        # Sort: tradable first, then by net_apr_30d descending
        opportunities.sort(key=lambda o: (o.tradable, o.net_apr_30d), reverse=True)
        return opportunities
