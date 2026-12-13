"""Paper Trading Broker: simulates dual-leg execution, fees, slippage, funding accrual, and Basis MtM."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from fundingcarry.config import AppConfig
from fundingcarry.models import (
    MarketSnapshot,
    PaperPosition,
    PnLAttribution,
    RebalanceAction,
    RebalanceActionType,
    utc_now,
)
from fundingcarry.storage import Storage


class PaperBroker:
    """Simulated Delta-Neutral Portfolio Ledger for Phase 1 validation."""

    def __init__(self, cfg: AppConfig, storage: Optional[Storage] = None) -> None:
        self.cfg = cfg
        self.storage = storage
        self.initial_capital_usd = cfg.portfolio.total_capital_usd
        self.positions: dict[str, PaperPosition] = {}
        self.closed_positions: list[PaperPosition] = []
        self.event_log: list[str] = []
        self._last_mark_ts: Optional[datetime] = None

        if self.storage is not None:
            for pos in self.storage.load_open_positions():
                self.positions[pos.pair_id] = pos

    def _log(self, msg: str) -> None:
        ts = utc_now().strftime("%H:%M:%S")
        self.event_log.append(f"[{ts}] {msg}")
        if len(self.event_log) > 100:
            self.event_log = self.event_log[-100:]

    def _taker_fee_bps(self, exchange: str, symbol: str) -> float:
        return self.cfg.get_fee_bps(exchange, symbol, is_maker=False)

    def open_pair(
        self,
        action: RebalanceAction,
        snapshot_map: dict[tuple[str, str], MarketSnapshot],
        now: Optional[datetime] = None,
    ) -> Optional[PaperPosition]:
        now = now or utc_now()
        s_snap = snapshot_map.get((action.short_exchange, action.symbol))
        l_snap = snapshot_map.get((action.long_exchange, action.symbol))
        if not s_snap or not l_snap or not s_snap.orderbook or not l_snap.orderbook:
            return None

        notional = action.notional_usd
        short_mid = s_snap.mid_price
        long_mid = l_snap.mid_price
        if short_mid <= 0 or long_mid <= 0:
            return None

        # Simulate realistic VWAP execution slippage against live top-5 book
        short_slip_bps = s_snap.orderbook.estimate_vwap_slippage_bps("sell", notional)
        long_slip_bps = l_snap.orderbook.estimate_vwap_slippage_bps("buy", notional)
        if short_slip_bps == float("inf") or long_slip_bps == float("inf"):
            return None

        short_fill_px = short_mid * (1.0 - short_slip_bps / 10_000.0)
        long_fill_px = long_mid * (1.0 + long_slip_bps / 10_000.0)

        avg_mid = (short_mid + long_mid) / 2.0
        qty_base = notional / avg_mid

        fee_bps_sum = self._taker_fee_bps(action.short_exchange, action.symbol) + self._taker_fee_bps(
            action.long_exchange, action.symbol
        )
        entry_fee_usd = notional * (fee_bps_sum / 10_000.0)
        entry_slip_usd = notional * ((short_slip_bps + long_slip_bps) / 10_000.0)

        pos = PaperPosition(
            pair_id=action.target_pair_id,
            symbol=action.symbol,
            short_exchange=action.short_exchange,
            long_exchange=action.long_exchange,
            notional_usd=notional,
            qty_base=qty_base,
            short_entry_price=short_fill_px,
            long_entry_price=long_fill_px,
            opened_at=now,
            entry_fee_usd=entry_fee_usd,
            entry_slippage_usd=entry_slip_usd,
            last_short_price=short_mid,
            last_long_price=long_mid,
            last_gross_apr=action.expected_apr,
            status="OPEN",
        )
        self.positions[pos.pair_id] = pos
        self._log(
            f"OPEN {pos.pair_id} ${notional:,.0f}/leg | fee=${entry_fee_usd:.2f} slip=${entry_slip_usd:.2f} | {action.reason}"
        )
        if self.storage is not None:
            self.storage.upsert_position(pos)
            self.storage.record_fill(
                pair_id=pos.pair_id,
                action="OPEN",
                notional_usd=notional,
                short_price=short_fill_px,
                long_price=long_fill_px,
                fee_usd=entry_fee_usd,
                slippage_usd=entry_slip_usd,
                reason=action.reason,
                timestamp=now,
            )
        return pos

    def close_pair(
        self,
        pair_id: str,
        reason: str,
        snapshot_map: dict[tuple[str, str], MarketSnapshot],
        now: Optional[datetime] = None,
    ) -> Optional[PaperPosition]:
        now = now or utc_now()
        pos = self.positions.get(pair_id)
        if pos is None or pos.status != "OPEN":
            return None

        s_snap = snapshot_map.get((pos.short_exchange, pos.symbol))
        l_snap = snapshot_map.get((pos.long_exchange, pos.symbol))

        short_mid = s_snap.mid_price if s_snap and s_snap.mid_price > 0 else pos.last_short_price
        long_mid = l_snap.mid_price if l_snap and l_snap.mid_price > 0 else pos.last_long_price

        short_slip_bps = (
            s_snap.orderbook.estimate_vwap_slippage_bps("buy", pos.notional_usd)
            if s_snap and s_snap.orderbook
            else 5.0
        )
        long_slip_bps = (
            l_snap.orderbook.estimate_vwap_slippage_bps("sell", pos.notional_usd)
            if l_snap and l_snap.orderbook
            else 5.0
        )
        if short_slip_bps == float("inf"):
            short_slip_bps = 15.0
        if long_slip_bps == float("inf"):
            long_slip_bps = 15.0

        short_exit_px = short_mid * (1.0 + short_slip_bps / 10_000.0)
        long_exit_px = long_mid * (1.0 - long_slip_bps / 10_000.0)

        fee_bps_sum = self._taker_fee_bps(pos.short_exchange, pos.symbol) + self._taker_fee_bps(
            pos.long_exchange, pos.symbol
        )
        exit_fee_usd = pos.notional_usd * (fee_bps_sum / 10_000.0)
        exit_slip_usd = pos.notional_usd * ((short_slip_bps + long_slip_bps) / 10_000.0)

        # Finalize Basis MtM at exit mid prices (slippage tracked separately)
        pos.basis_mtm_usd = pos.qty_base * (
            (pos.short_entry_price - short_mid) + (long_mid - pos.long_entry_price)
        )
        pos.exit_fee_usd = exit_fee_usd
        pos.exit_slippage_usd = exit_slip_usd
        pos.last_short_price = short_mid
        pos.last_long_price = long_mid
        pos.status = "CLOSED"
        pos.closed_at = now

        del self.positions[pair_id]
        self.closed_positions.append(pos)

        self._log(
            f"CLOSE {pos.pair_id} | net=${pos.net_pnl_usd:+.2f} (fund=${pos.accrued_funding_usd:+.2f}, basis=${pos.basis_mtm_usd:+.2f}) | {reason}"
        )
        if self.storage is not None:
            self.storage.upsert_position(pos)
            self.storage.record_fill(
                pair_id=pos.pair_id,
                action="CLOSE",
                notional_usd=pos.notional_usd,
                short_price=short_exit_px,
                long_price=long_exit_px,
                fee_usd=exit_fee_usd,
                slippage_usd=exit_slip_usd,
                reason=reason,
                timestamp=now,
            )
        return pos

    def apply_actions(
        self,
        actions: list[RebalanceAction],
        snapshot_map: dict[tuple[str, str], MarketSnapshot],
        now: Optional[datetime] = None,
    ) -> None:
        now = now or utc_now()
        for act in actions:
            if act.action == RebalanceActionType.CLOSE:
                self.close_pair(act.target_pair_id, act.reason, snapshot_map, now=now)
            elif act.action == RebalanceActionType.OPEN:
                self.open_pair(act, snapshot_map, now=now)
            elif act.action == RebalanceActionType.SWITCH:
                if act.close_pair_id:
                    self.close_pair(act.close_pair_id, act.reason, snapshot_map, now=now)
                self.open_pair(act, snapshot_map, now=now)

    def mark_to_market(
        self,
        snapshot_map: dict[tuple[str, str], MarketSnapshot],
        now: Optional[datetime] = None,
    ) -> PnLAttribution:
        now = now or utc_now()
        dt_hours = 0.0
        if self._last_mark_ts is not None:
            dt_hours = max(0.0, (now - self._last_mark_ts).total_seconds() / 3600.0)
        self._last_mark_ts = now

        for pos in self.positions.values():
            s_snap = snapshot_map.get((pos.short_exchange, pos.symbol))
            l_snap = snapshot_map.get((pos.long_exchange, pos.symbol))
            if not s_snap or not l_snap:
                continue

            if s_snap.mid_price > 0:
                pos.last_short_price = s_snap.mid_price
            if l_snap.mid_price > 0:
                pos.last_long_price = l_snap.mid_price

            # Accrue funding PnL proportionally over elapsed dt_hours
            if (
                dt_hours > 0
                and s_snap.funding_rate_1h is not None
                and l_snap.funding_rate_1h is not None
            ):
                carry_1h = s_snap.funding_rate_1h - l_snap.funding_rate_1h
                pos.accrued_funding_usd += pos.notional_usd * carry_1h * dt_hours

            # Mark-to-market basis PnL (short leg gains when price drops; long gains when rises)
            if pos.last_short_price > 0 and pos.last_long_price > 0:
                pos.basis_mtm_usd = pos.qty_base * (
                    (pos.short_entry_price - pos.last_short_price)
                    + (pos.last_long_price - pos.long_entry_price)
                )

            if self.storage is not None:
                self.storage.upsert_position(pos)

        all_pos = list(self.positions.values()) + self.closed_positions
        funding_total = sum(p.accrued_funding_usd for p in all_pos)
        basis_total = sum(p.basis_mtm_usd for p in all_pos)
        fees_total = sum(p.total_fees_usd for p in all_pos)
        slip_total = sum(p.total_slippage_usd for p in all_pos)
        net_pnl = funding_total + basis_total - fees_total - slip_total
        equity = self.initial_capital_usd + net_pnl
        gross_notional = sum(2.0 * p.notional_usd for p in self.positions.values())

        attr = PnLAttribution(
            timestamp=now,
            equity_usd=equity,
            funding_earned_usd=funding_total,
            basis_mtm_usd=basis_total,
            fees_paid_usd=fees_total,
            slippage_usd=slip_total,
            net_pnl_usd=net_pnl,
            gross_notional_usd=gross_notional,
            open_pairs=len(self.positions),
        )
        if self.storage is not None:
            self.storage.record_pnl_attribution(attr)
        return attr
