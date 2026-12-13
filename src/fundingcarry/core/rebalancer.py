"""Hysteresis-based Portfolio Optimizer & Auto-Rebalance Decision Engine."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Optional

from fundingcarry.config import AppConfig
from fundingcarry.core.scanner import HOURS_PER_YEAR
from fundingcarry.models import (
    MarketSnapshot,
    Opportunity,
    PaperPosition,
    RebalanceAction,
    RebalanceActionType,
    utc_now,
)


class RebalanceEngine:
    """Decides OPEN / CLOSE / SWITCH actions with hysteresis and friction-aware payback."""

    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg

    def _is_near_settlement(
        self,
        snap_short: Optional[MarketSnapshot],
        snap_long: Optional[MarketSnapshot],
        now: datetime,
    ) -> bool:
        avoid_s = self.cfg.scanner.settlement_avoid_minutes * 60.0
        for snap in (snap_short, snap_long):
            if snap and snap.next_funding_time:
                delta_s = (snap.next_funding_time - now).total_seconds()
                if 0.0 <= delta_s <= avoid_s:
                    return True
        return False

    def _compute_target_notional(
        self,
        opp: Opportunity,
        used_gross_notional: float,
        exchange_notional: dict[str, float],
    ) -> float:
        p = self.cfg.portfolio
        rem_gross_per_leg = max(0.0, (p.max_gross_notional_usd - used_gross_notional) / 2.0)
        rem_short = max(0.0, p.max_exchange_notional_usd - exchange_notional[opp.short_exchange])
        rem_long = max(0.0, p.max_exchange_notional_usd - exchange_notional[opp.long_exchange])
        depth_cap = opp.bottleneck_top5_usd * p.max_depth_participation

        size = min(p.max_pair_notional_usd, rem_gross_per_leg, rem_short, rem_long, depth_cap)
        if size < p.min_pair_notional_usd:
            return 0.0
        return round(size, 2)

    def evaluate(
        self,
        open_positions: list[PaperPosition],
        opportunities: list[Opportunity],
        snapshot_map: dict[tuple[str, str], MarketSnapshot],
        kill_switch_active: bool = False,
        now: Optional[datetime] = None,
    ) -> list[RebalanceAction]:
        now = now or utc_now()
        rb = self.cfg.rebalancer
        opp_by_id = {o.pair_id: o for o in opportunities}
        actions: list[RebalanceAction] = []
        closing_ids: set[str] = set()

        # 1. Evaluate EXIT rules on currently open positions
        for pos in open_positions:
            if pos.status != "OPEN":
                continue
            s_snap = snapshot_map.get((pos.short_exchange, pos.symbol))
            l_snap = snapshot_map.get((pos.long_exchange, pos.symbol))

            if (
                s_snap is None
                or l_snap is None
                or s_snap.funding_rate_1h is None
                or l_snap.funding_rate_1h is None
            ):
                continue

            cur_rate_1h = s_snap.funding_rate_1h - l_snap.funding_rate_1h
            cur_apr = cur_rate_1h * HOURS_PER_YEAR
            pos.last_gross_apr = cur_apr

            if rb.exit_on_negative_carry and cur_rate_1h <= 0:
                actions.append(
                    RebalanceAction(
                        action=RebalanceActionType.CLOSE,
                        target_pair_id=pos.pair_id,
                        symbol=pos.symbol,
                        short_exchange=pos.short_exchange,
                        long_exchange=pos.long_exchange,
                        notional_usd=pos.notional_usd,
                        reason=f"negative_carry_flip ({cur_apr * 100:.1f}% APR)",
                        expected_apr=cur_apr,
                    )
                )
                closing_ids.add(pos.pair_id)
                continue

            if cur_apr < rb.exit_apr:
                if pos.low_carry_since is None:
                    pos.low_carry_since = now
                elapsed_min = (now - pos.low_carry_since).total_seconds() / 60.0
                if elapsed_min >= rb.exit_confirm_minutes:
                    actions.append(
                        RebalanceAction(
                            action=RebalanceActionType.CLOSE,
                            target_pair_id=pos.pair_id,
                            symbol=pos.symbol,
                            short_exchange=pos.short_exchange,
                            long_exchange=pos.long_exchange,
                            notional_usd=pos.notional_usd,
                            reason=f"low_carry_sustained ({cur_apr * 100:.1f}% < {rb.exit_apr * 100:.1f}% for {elapsed_min:.0f}m)",
                            expected_apr=cur_apr,
                        )
                    )
                    closing_ids.add(pos.pair_id)
            else:
                pos.low_carry_since = None

        # If kill switch is active, do not open or switch into new risk
        if kill_switch_active:
            return actions

        remaining_open = [
            p for p in open_positions if p.status == "OPEN" and p.pair_id not in closing_ids
        ]
        open_pair_ids = {p.pair_id for p in remaining_open}
        open_symbols = {p.symbol for p in remaining_open}

        used_gross = sum(2.0 * p.notional_usd for p in remaining_open)
        exch_notional: dict[str, float] = defaultdict(float)
        for p in remaining_open:
            exch_notional[p.short_exchange] += p.notional_usd
            exch_notional[p.long_exchange] += p.notional_usd

        # Eligible new candidates
        candidates = [
            o
            for o in opportunities
            if o.tradable
            and o.pair_id not in open_pair_ids
            and o.net_apr_30d >= rb.entry_apr
            and o.payback_days <= rb.entry_max_payback_days
        ]

        # 2. Evaluate OPEN rules if we have slot & capital capacity
        for opp in candidates:
            if len(remaining_open) + sum(
                1 for a in actions if a.action == RebalanceActionType.OPEN
            ) >= rb.max_concurrent_pairs:
                break
            if opp.symbol in open_symbols:
                continue

            s_snap = snapshot_map.get((opp.short_exchange, opp.symbol))
            l_snap = snapshot_map.get((opp.long_exchange, opp.symbol))
            if self._is_near_settlement(s_snap, l_snap, now):
                continue

            size = self._compute_target_notional(opp, used_gross, exch_notional)
            if size <= 0:
                continue

            actions.append(
                RebalanceAction(
                    action=RebalanceActionType.OPEN,
                    target_pair_id=opp.pair_id,
                    symbol=opp.symbol,
                    short_exchange=opp.short_exchange,
                    long_exchange=opp.long_exchange,
                    notional_usd=size,
                    reason=f"entry_signal (Net {opp.net_apr_30d * 100:.1f}% APR, payback {opp.payback_days:.2f}d)",
                    expected_apr=opp.net_apr_30d,
                    payback_days=opp.payback_days,
                )
            )
            open_pair_ids.add(opp.pair_id)
            open_symbols.add(opp.symbol)
            used_gross += 2.0 * size
            exch_notional[opp.short_exchange] += size
            exch_notional[opp.long_exchange] += size

        # 3. Evaluate SWITCH rules when portfolio is at max_concurrent_pairs
        if remaining_open and len(remaining_open) >= rb.max_concurrent_pairs:
            weakest = min(remaining_open, key=lambda p: p.last_gross_apr)
            for opp in candidates:
                if opp.pair_id in open_pair_ids or (
                    opp.symbol in open_symbols and opp.symbol != weakest.symbol
                ):
                    continue

                s_snap = snapshot_map.get((opp.short_exchange, opp.symbol))
                l_snap = snapshot_map.get((opp.long_exchange, opp.symbol))
                if self._is_near_settlement(s_snap, l_snap, now):
                    continue

                apr_gain = opp.gross_apr - weakest.last_gross_apr
                if apr_gain < rb.min_switch_apr_gain:
                    continue

                # Estimate close friction of weakest + open friction of candidate
                weak_opp = opp_by_id.get(weakest.pair_id)
                close_cost_bps = (weak_opp.rt_cost_bps / 2.0) if weak_opp else 12.0
                open_cost_bps = opp.rt_cost_bps / 2.0
                switch_cost_bps = close_cost_bps + open_cost_bps

                inc_daily_bps = (apr_gain / 365.0) * 10_000.0
                switch_payback = (
                    switch_cost_bps / inc_daily_bps if inc_daily_bps > 0 else float("inf")
                )

                if switch_payback <= rb.switch_payback_days:
                    # Recompute size assuming weakest is closed
                    adj_gross = max(0.0, used_gross - 2.0 * weakest.notional_usd)
                    adj_exch = defaultdict(float, exch_notional)
                    adj_exch[weakest.short_exchange] = max(
                        0.0, adj_exch[weakest.short_exchange] - weakest.notional_usd
                    )
                    adj_exch[weakest.long_exchange] = max(
                        0.0, adj_exch[weakest.long_exchange] - weakest.notional_usd
                    )
                    size = self._compute_target_notional(opp, adj_gross, adj_exch)
                    if size <= 0:
                        continue

                    actions.append(
                        RebalanceAction(
                            action=RebalanceActionType.SWITCH,
                            target_pair_id=opp.pair_id,
                            close_pair_id=weakest.pair_id,
                            symbol=opp.symbol,
                            short_exchange=opp.short_exchange,
                            long_exchange=opp.long_exchange,
                            notional_usd=size,
                            reason=(
                                f"switch {weakest.pair_id} ({weakest.last_gross_apr * 100:.1f}%) -> "
                                f"{opp.pair_id} ({opp.gross_apr * 100:.1f}%, payback {switch_payback:.2f}d)"
                            ),
                            expected_apr=opp.net_apr_30d,
                            payback_days=switch_payback,
                        )
                    )
                    break

        return actions
