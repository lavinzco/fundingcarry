"""Main async orchestrator & CLI for Phase 1 Read-Only Monitor + Paper Trading."""

from __future__ import annotations

import argparse
import asyncio
from typing import Optional

from rich.console import Console
from rich.live import Live

from fundingcarry.adapters.registry import build_adapters
from fundingcarry.config import AppConfig, load_config
from fundingcarry.core.paper_broker import PaperBroker
from fundingcarry.core.rebalancer import RebalanceEngine
from fundingcarry.core.risk_monitor import RiskMonitor
from fundingcarry.core.scanner import OpportunityScanner
from fundingcarry.models import MarketSnapshot
from fundingcarry.storage import Storage
from fundingcarry.ui.dashboard import render_dashboard


async def run_engine(
    cfg: AppConfig,
    mode: str = "live",
    interval_s: Optional[float] = None,
    max_ticks: Optional[int] = None,
    use_db: bool = True,
    interactive_tui: bool = True,
) -> None:
    poll_interval = interval_s if interval_s is not None else cfg.runtime.poll_interval_seconds
    adapters = build_adapters(cfg, mode=mode)
    scanner = OpportunityScanner(cfg)
    rebalancer = RebalanceEngine(cfg)
    risk_monitor = RiskMonitor(cfg)
    storage = Storage(cfg.runtime.db_path) if use_db else None
    broker = PaperBroker(cfg, storage=storage)
    console = Console()

    cycle = 0

    async def _step():
        nonlocal cycle
        cycle += 1
        results = await asyncio.gather(*(a.fetch_snapshots() for a in adapters))
        all_snaps: list[MarketSnapshot] = [s for batch in results for s in batch]
        snap_map: dict[tuple[str, str], MarketSnapshot] = {
            (s.exchange, s.symbol): s for s in all_snaps if s.is_valid
        }
        health = [a.last_health for a in adapters]

        opps = scanner.scan(all_snaps)
        if storage is not None:
            storage.record_opportunities(opps, limit=cfg.runtime.top_n_display)

        # Mark existing positions to market and accrue funding before evaluating risk/rebalance
        pnl = broker.mark_to_market(snap_map)
        alerts = risk_monitor.evaluate(
            venue_health=health,
            positions=list(broker.positions.values()),
            snapshot_map=snap_map,
            pnl=pnl,
        )

        actions = rebalancer.evaluate(
            open_positions=list(broker.positions.values()),
            opportunities=opps,
            snapshot_map=snap_map,
            kill_switch_active=risk_monitor.kill_switch_active,
        )
        if actions:
            broker.apply_actions(actions, snap_map)
            pnl = broker.mark_to_market(snap_map)

        return render_dashboard(
            mode=mode,
            cycle=cycle,
            capital_usd=cfg.portfolio.total_capital_usd,
            venue_health=health,
            opportunities=opps,
            open_positions=list(broker.positions.values()),
            pnl=pnl,
            alerts=alerts,
            event_log=broker.event_log,
            kill_switch_active=risk_monitor.kill_switch_active,
            top_n=cfg.runtime.top_n_display,
        )

    try:
        if interactive_tui:
            first_view = await _step()
            with Live(first_view, console=console, refresh_per_second=2, screen=False) as live:
                while max_ticks is None or cycle < max_ticks:
                    await asyncio.sleep(poll_interval)
                    live.update(await _step())
        else:
            view = None
            target = max_ticks or 1
            while cycle < target:
                view = await _step()
                if cycle < target and poll_interval > 0:
                    await asyncio.sleep(poll_interval)
            if view is not None:
                console.print(view)
    except KeyboardInterrupt:
        pass
    finally:
        await asyncio.gather(*(a.close() for a in adapters), return_exceptions=True)
        if storage is not None:
            storage.close()


def cli(argv: Optional[list[str]] = None) -> None:
    parser = argparse.ArgumentParser(
        description="Cross-PerpDEX Funding Carry Monitor & Paper Trading System (Phase 1)"
    )
    parser.add_argument(
        "--config",
        default="config/fees_and_limits.yaml",
        help="Path to YAML configuration file",
    )
    parser.add_argument(
        "--mode",
        choices=("live", "demo"),
        default="live",
        help="'live' polls public exchange APIs; 'demo' runs synthetic market simulator",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=None,
        help="Polling interval in seconds (overrides config)",
    )
    parser.add_argument(
        "--ticks",
        type=int,
        default=None,
        help="Run N polling cycles then exit (default: run indefinitely)",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single non-interactive snapshot and print dashboard",
    )
    parser.add_argument(
        "--no-db",
        action="store_true",
        help="Disable SQLite persistence",
    )
    args = parser.parse_args(argv)
    cfg = load_config(args.config)

    max_ticks = 1 if args.once else args.ticks
    interactive = not args.once and max_ticks is None

    asyncio.run(
        run_engine(
            cfg=cfg,
            mode=args.mode,
            interval_s=args.interval,
            max_ticks=max_ticks,
            use_db=not args.no_db,
            interactive_tui=interactive,
        )
    )


if __name__ == "__main__":
    cli()
