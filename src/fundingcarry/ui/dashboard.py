"""Rich Live Terminal Dashboard for Phase 1 Monitoring & Paper Trading."""

from __future__ import annotations

from rich import box
from rich.console import Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from fundingcarry.models import (
    Opportunity,
    PaperPosition,
    PnLAttribution,
    RiskAlert,
    VenueHealth,
    utc_now,
)


def _fmt_pnl(val: float) -> Text:
    color = "green" if val >= 0 else "red"
    return Text(f"${val:+.2f}", style=color)


def _fmt_apr(val: float) -> Text:
    pct = val * 100.0
    if pct >= 35.0:
        style = "bold green"
    elif pct >= 15.0:
        style = "green"
    elif pct >= 0.0:
        style = "yellow"
    else:
        style = "bold red"
    return Text(f"{pct:+.1f}%", style=style)


def render_dashboard(
    mode: str,
    cycle: int,
    capital_usd: float,
    venue_health: list[VenueHealth],
    opportunities: list[Opportunity],
    open_positions: list[PaperPosition],
    pnl: PnLAttribution,
    alerts: list[RiskAlert],
    event_log: list[str],
    kill_switch_active: bool = False,
    top_n: int = 12,
) -> Group:
    """Build a complete Rich renderable representing the current system state."""
    now_str = utc_now().strftime("%Y-%m-%d %H:%M:%S UTC")
    lev = pnl.gross_notional_usd / pnl.equity_usd if pnl.equity_usd > 0 else 0.0
    ks_badge = "[bold red]KILL-SWITCH ON[/]" if kill_switch_active else "[bold green]NORMAL[/]"
    mode_badge = "[bold cyan]LIVE[/]" if mode == "live" else "[bold magenta]DEMO-SIM[/]"

    header_text = (
        f"Mode: {mode_badge}  |  Cycle: [bold]{cycle}[/]  |  {now_str}  |  Risk: {ks_badge}\n"
        f"Capital: [bold]${capital_usd:,.0f}[/]  |  "
        f"Equity: [bold]${pnl.equity_usd:,.2f}[/]  |  "
        f"Net PnL: [{'green' if pnl.net_pnl_usd >= 0 else 'red'}]{pnl.net_pnl_usd:+.2f}[/]  "
        f"(Fund: {pnl.funding_earned_usd:+.2f}, Basis: {pnl.basis_mtm_usd:+.2f}, "
        f"Fee: -{pnl.fees_paid_usd:.2f}, Slip: -{pnl.slippage_usd:.2f})  |  "
        f"Gross Notional: [bold]${pnl.gross_notional_usd:,.0f}[/] ({lev:.2f}x)"
    )
    header = Panel(header_text, title="FundingCarry Phase 1 — Terminal Dashboard", border_style="cyan")

    # 1. Venue Health Table
    vh_table = Table(title="Venue Health & Guard Status", box=box.SIMPLE_HEAVY, expand=True)
    vh_table.add_column("Venue", style="bold")
    vh_table.add_column("Status")
    vh_table.add_column("Policy")
    vh_table.add_column("Markets (Valid/All)", justify="right")
    vh_table.add_column("Latency", justify="right")
    vh_table.add_column("Note / Error")

    for vh in venue_health:
        status = Text("OK", style="bold green") if vh.ok else Text("ERR", style="bold red")
        if vh.enabled_for_trading and vh.unit_verified:
            policy = Text("TRADABLE", style="green")
        else:
            policy = Text("OBS-ONLY", style="bold yellow")
        note = vh.error[:50] if vh.error else ("unit unverified" if not vh.unit_verified else "ok")
        vh_table.add_row(
            vh.exchange,
            status,
            policy,
            f"{vh.valid_markets_count}/{vh.markets_count}",
            f"{vh.latency_ms:.0f} ms",
            note,
        )

    # 2. Top Opportunities Table
    opp_table = Table(
        title=f"Top Cross-Venue Funding Opportunities (showing up to {top_n})",
        box=box.SIMPLE_HEAVY,
        expand=True,
    )
    opp_table.add_column("Pair (Short > Long)", style="bold")
    opp_table.add_column("Gross APR", justify="right")
    opp_table.add_column("Net APR (30d)", justify="right")
    opp_table.add_column("RT Cost", justify="right")
    opp_table.add_column("Spread", justify="right")
    opp_table.add_column("Payback", justify="right")
    opp_table.add_column("Top5 Depth", justify="right")
    opp_table.add_column("Pos%", justify="right")
    opp_table.add_column("Status")

    for o in opportunities[:top_n]:
        pb_str = f"{o.payback_days:.2f}d" if o.payback_days < 99.0 else ">99d"
        st = (
            Text("TRADABLE", style="bold green")
            if o.tradable
            else Text(o.rejection_reason or "FILTERED", style="yellow")
        )
        opp_table.add_row(
            f"{o.symbol} | {o.short_exchange} > {o.long_exchange}",
            _fmt_apr(o.gross_apr),
            _fmt_apr(o.net_apr_30d),
            f"{o.rt_cost_bps:.1f} bps",
            f"{o.spread_sum_bps:.1f} bps",
            pb_str,
            f"${o.bottleneck_top5_usd:,.0f}",
            f"{o.positive_ratio * 100:.0f}%",
            st,
        )
    if not opportunities:
        opp_table.add_row("No valid cross-venue pairs yet", "-", "-", "-", "-", "-", "-", "-", "-")

    # 3. Paper Positions Table
    pos_table = Table(title="Paper Portfolio (Open Delta-Neutral Pairs)", box=box.SIMPLE_HEAVY, expand=True)
    pos_table.add_column("Pair (Short > Long)", style="bold")
    pos_table.add_column("Leg Size", justify="right")
    pos_table.add_column("Live APR", justify="right")
    pos_table.add_column("Funding PnL", justify="right")
    pos_table.add_column("Basis MtM", justify="right")
    pos_table.add_column("Fees+Slip", justify="right")
    pos_table.add_column("Net PnL", justify="right")

    for p in open_positions:
        pos_table.add_row(
            f"{p.symbol} | {p.short_exchange} > {p.long_exchange}",
            f"${p.notional_usd:,.0f}",
            _fmt_apr(p.last_gross_apr),
            _fmt_pnl(p.accrued_funding_usd),
            _fmt_pnl(p.basis_mtm_usd),
            Text(f"-${p.total_fees_usd + p.total_slippage_usd:.2f}", style="yellow"),
            _fmt_pnl(p.net_pnl_usd),
        )
    if not open_positions:
        pos_table.add_row("No open paper positions", "-", "-", "-", "-", "-", "-")

    # 4. Risk Alerts & Recent Events
    lines: list[str] = []
    for a in alerts[:5]:
        color = {"CRITICAL": "bold red", "WARN": "yellow", "INFO": "cyan"}.get(a.severity, "white")
        lines.append(f"[{color}][{a.severity}] {a.code}: {a.message}[/]")
    if event_log:
        lines.append("[dim]--- Recent Paper Events ---[/]")
        for ev in event_log[-5:]:
            lines.append(ev)
    if not lines:
        lines.append("[green]All checks nominal.[/]")
    events_panel = Panel("\n".join(lines), title="Risk Monitor & Paper Execution Log", border_style="blue")

    return Group(header, vh_table, opp_table, pos_table, events_panel)
