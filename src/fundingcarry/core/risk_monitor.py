"""Real-time Risk Monitor & Kill-Switch Guard."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Optional

from fundingcarry.config import AppConfig
from fundingcarry.models import (
    MarketSnapshot,
    PaperPosition,
    PnLAttribution,
    RiskAlert,
    VenueHealth,
    utc_now,
)


class RiskMonitor:
    """Monitors venue staleness, net delta drift, margin ratio, basis spikes, and drawdown."""

    def __init__(self, cfg: AppConfig) -> None:
        self.cfg = cfg
        self.kill_switch_active: bool = False
        self.kill_switch_reason: str = ""
        self._peak_equity_usd: float = cfg.portfolio.total_capital_usd
        self.active_alerts: list[RiskAlert] = []

    def evaluate(
        self,
        venue_health: list[VenueHealth],
        positions: list[PaperPosition],
        snapshot_map: dict[tuple[str, str], MarketSnapshot],
        pnl: PnLAttribution,
        now: Optional[datetime] = None,
    ) -> list[RiskAlert]:
        now = now or utc_now()
        r = self.cfg.risk
        alerts: list[RiskAlert] = []

        # 1. Track peak equity & daily drawdown kill switch
        if pnl.equity_usd > self._peak_equity_usd:
            self._peak_equity_usd = pnl.equity_usd
        drawdown_pct = (
            (self._peak_equity_usd - pnl.equity_usd) / self._peak_equity_usd
            if self._peak_equity_usd > 0
            else 0.0
        )
        if drawdown_pct >= r.max_daily_drawdown_pct:
            self.kill_switch_active = True
            self.kill_switch_reason = f"drawdown {drawdown_pct * 100:.2f}% >= {r.max_daily_drawdown_pct * 100:.1f}%"
            alerts.append(
                RiskAlert(
                    severity="CRITICAL",
                    code="KILL_SWITCH_DRAWDOWN",
                    message=f"Kill switch triggered: {self.kill_switch_reason}",
                    timestamp=now,
                )
            )

        # 2. Venue connectivity & heartbeat staleness
        for vh in venue_health:
            if not vh.unit_verified:
                alerts.append(
                    RiskAlert(
                        severity="INFO",
                        code="VENUE_UNVERIFIED",
                        message=f"{vh.exchange}: observe-only (funding unit unverified)",
                        timestamp=now,
                    )
                )
            if not vh.ok:
                alerts.append(
                    RiskAlert(
                        severity="WARN",
                        code="VENUE_DOWN",
                        message=f"{vh.exchange} poll error: {vh.error[:80]}",
                        timestamp=now,
                    )
                )
            elif vh.last_update is not None:
                age = (now - vh.last_update).total_seconds()
                if age > r.max_data_age_seconds:
                    alerts.append(
                        RiskAlert(
                            severity="WARN",
                            code="STALE_DATA",
                            message=f"{vh.exchange} data stale ({age:.0f}s)",
                            timestamp=now,
                        )
                    )

        # 3. Position-level net delta & basis jump checks
        venue_notional: dict[str, float] = defaultdict(float)
        for pos in positions:
            if pos.status != "OPEN":
                continue
            venue_notional[pos.short_exchange] += pos.notional_usd
            venue_notional[pos.long_exchange] += pos.notional_usd

            short_cur_notional = pos.qty_base * pos.last_short_price
            long_cur_notional = pos.qty_base * pos.last_long_price
            if pos.notional_usd > 0 and short_cur_notional > 0 and long_cur_notional > 0:
                delta_ratio = abs(short_cur_notional - long_cur_notional) / pos.notional_usd
                if delta_ratio > r.max_net_delta_ratio:
                    alerts.append(
                        RiskAlert(
                            severity="WARN",
                            code="DELTA_DRIFT",
                            message=f"{pos.pair_id} net delta drift {delta_ratio * 100:.2f}%",
                            timestamp=now,
                        )
                    )

            for exch in (pos.short_exchange, pos.long_exchange):
                snap = snapshot_map.get((exch, pos.symbol))
                if snap and abs(snap.basis_bps) > r.max_basis_jump_bps:
                    alerts.append(
                        RiskAlert(
                            severity="WARN",
                            code="BASIS_JUMP",
                            message=f"{exch}:{pos.symbol} mark-index basis {snap.basis_bps:+.1f} bps",
                            timestamp=now,
                        )
                    )

        # 4. Simulated margin ratio check assuming capital split evenly across active venues
        active_venues = max(len(venue_notional), 1)
        per_venue_equity = pnl.equity_usd / active_venues
        for exch, notl in venue_notional.items():
            if notl > 0:
                margin_ratio = per_venue_equity / notl
                if margin_ratio < r.min_margin_ratio:
                    alerts.append(
                        RiskAlert(
                            severity="CRITICAL",
                            code="LOW_MARGIN",
                            message=f"{exch} simulated margin ratio {margin_ratio * 100:.1f}% < {r.min_margin_ratio * 100:.0f}%",
                            timestamp=now,
                        )
                    )

        self.active_alerts = alerts
        return alerts
