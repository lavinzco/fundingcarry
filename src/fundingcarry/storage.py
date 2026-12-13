"""SQLite state persistence for paper positions, fills, opportunities, and PnL attribution."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Iterable

from fundingcarry.models import Opportunity, PaperPosition, PnLAttribution


class Storage:
    """Lightweight SQLite store for Phase 1 monitoring and paper trading ledger."""

    def __init__(self, db_path: str | Path = "data/fundingcarry.db") -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path))
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        cur = self._conn.cursor()
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS paper_positions (
                pair_id TEXT PRIMARY KEY,
                symbol TEXT NOT NULL,
                short_exchange TEXT NOT NULL,
                long_exchange TEXT NOT NULL,
                notional_usd REAL NOT NULL,
                qty_base REAL NOT NULL,
                short_entry_price REAL NOT NULL,
                long_entry_price REAL NOT NULL,
                opened_at TEXT NOT NULL,
                entry_fee_usd REAL NOT NULL,
                entry_slippage_usd REAL NOT NULL,
                accrued_funding_usd REAL NOT NULL,
                basis_mtm_usd REAL NOT NULL,
                last_short_price REAL NOT NULL,
                last_long_price REAL NOT NULL,
                last_gross_apr REAL NOT NULL,
                status TEXT NOT NULL,
                closed_at TEXT,
                exit_fee_usd REAL NOT NULL,
                exit_slippage_usd REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS paper_fills (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                pair_id TEXT NOT NULL,
                action TEXT NOT NULL,
                notional_usd REAL NOT NULL,
                short_price REAL NOT NULL,
                long_price REAL NOT NULL,
                fee_usd REAL NOT NULL,
                slippage_usd REAL NOT NULL,
                reason TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS pnl_attribution (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                equity_usd REAL NOT NULL,
                funding_earned_usd REAL NOT NULL,
                basis_mtm_usd REAL NOT NULL,
                fees_paid_usd REAL NOT NULL,
                slippage_usd REAL NOT NULL,
                net_pnl_usd REAL NOT NULL,
                gross_notional_usd REAL NOT NULL,
                open_pairs INTEGER NOT NULL
            );

            CREATE TABLE IF NOT EXISTS opportunities_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                pair_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                short_exchange TEXT NOT NULL,
                long_exchange TEXT NOT NULL,
                gross_apr REAL NOT NULL,
                net_apr_30d REAL NOT NULL,
                rt_cost_bps REAL NOT NULL,
                payback_days REAL NOT NULL,
                bottleneck_top5_usd REAL NOT NULL,
                tradable INTEGER NOT NULL,
                rejection_reason TEXT NOT NULL
            );
            """
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def upsert_position(self, pos: PaperPosition) -> None:
        self._conn.execute(
            """
            INSERT INTO paper_positions (
                pair_id, symbol, short_exchange, long_exchange, notional_usd, qty_base,
                short_entry_price, long_entry_price, opened_at, entry_fee_usd, entry_slippage_usd,
                accrued_funding_usd, basis_mtm_usd, last_short_price, last_long_price,
                last_gross_apr, status, closed_at, exit_fee_usd, exit_slippage_usd
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(pair_id) DO UPDATE SET
                notional_usd=excluded.notional_usd,
                qty_base=excluded.qty_base,
                accrued_funding_usd=excluded.accrued_funding_usd,
                basis_mtm_usd=excluded.basis_mtm_usd,
                last_short_price=excluded.last_short_price,
                last_long_price=excluded.last_long_price,
                last_gross_apr=excluded.last_gross_apr,
                status=excluded.status,
                closed_at=excluded.closed_at,
                exit_fee_usd=excluded.exit_fee_usd,
                exit_slippage_usd=excluded.exit_slippage_usd
            """,
            (
                pos.pair_id,
                pos.symbol,
                pos.short_exchange,
                pos.long_exchange,
                pos.notional_usd,
                pos.qty_base,
                pos.short_entry_price,
                pos.long_entry_price,
                pos.opened_at.isoformat(),
                pos.entry_fee_usd,
                pos.entry_slippage_usd,
                pos.accrued_funding_usd,
                pos.basis_mtm_usd,
                pos.last_short_price,
                pos.last_long_price,
                pos.last_gross_apr,
                pos.status,
                pos.closed_at.isoformat() if pos.closed_at else None,
                pos.exit_fee_usd,
                pos.exit_slippage_usd,
            ),
        )
        self._conn.commit()

    def load_open_positions(self) -> list[PaperPosition]:
        rows = self._conn.execute(
            "SELECT * FROM paper_positions WHERE status = 'OPEN'"
        ).fetchall()
        positions: list[PaperPosition] = []
        for r in rows:
            positions.append(
                PaperPosition(
                    pair_id=r["pair_id"],
                    symbol=r["symbol"],
                    short_exchange=r["short_exchange"],
                    long_exchange=r["long_exchange"],
                    notional_usd=r["notional_usd"],
                    qty_base=r["qty_base"],
                    short_entry_price=r["short_entry_price"],
                    long_entry_price=r["long_entry_price"],
                    opened_at=datetime.fromisoformat(r["opened_at"]),
                    entry_fee_usd=r["entry_fee_usd"],
                    entry_slippage_usd=r["entry_slippage_usd"],
                    accrued_funding_usd=r["accrued_funding_usd"],
                    basis_mtm_usd=r["basis_mtm_usd"],
                    last_short_price=r["last_short_price"],
                    last_long_price=r["last_long_price"],
                    last_gross_apr=r["last_gross_apr"],
                    status=r["status"],
                    closed_at=datetime.fromisoformat(r["closed_at"]) if r["closed_at"] else None,
                    exit_fee_usd=r["exit_fee_usd"],
                    exit_slippage_usd=r["exit_slippage_usd"],
                )
            )
        return positions

    def record_fill(
        self,
        pair_id: str,
        action: str,
        notional_usd: float,
        short_price: float,
        long_price: float,
        fee_usd: float,
        slippage_usd: float,
        reason: str,
        timestamp: datetime,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO paper_fills (
                timestamp, pair_id, action, notional_usd, short_price, long_price,
                fee_usd, slippage_usd, reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                timestamp.isoformat(),
                pair_id,
                action,
                notional_usd,
                short_price,
                long_price,
                fee_usd,
                slippage_usd,
                reason,
            ),
        )
        self._conn.commit()

    def record_pnl_attribution(self, attr: PnLAttribution) -> None:
        self._conn.execute(
            """
            INSERT INTO pnl_attribution (
                timestamp, equity_usd, funding_earned_usd, basis_mtm_usd,
                fees_paid_usd, slippage_usd, net_pnl_usd, gross_notional_usd, open_pairs
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                attr.timestamp.isoformat(),
                attr.equity_usd,
                attr.funding_earned_usd,
                attr.basis_mtm_usd,
                attr.fees_paid_usd,
                attr.slippage_usd,
                attr.net_pnl_usd,
                attr.gross_notional_usd,
                attr.open_pairs,
            ),
        )
        self._conn.commit()

    def record_opportunities(self, opps: Iterable[Opportunity], limit: int = 20) -> None:
        rows = []
        for o in list(opps)[:limit]:
            rows.append(
                (
                    o.timestamp.isoformat(),
                    o.pair_id,
                    o.symbol,
                    o.short_exchange,
                    o.long_exchange,
                    o.gross_apr,
                    o.net_apr_30d,
                    o.rt_cost_bps,
                    o.payback_days if o.payback_days != float("inf") else -1.0,
                    o.bottleneck_top5_usd,
                    1 if o.tradable else 0,
                    o.rejection_reason,
                )
            )
        if not rows:
            return
        self._conn.executemany(
            """
            INSERT INTO opportunities_log (
                timestamp, pair_id, symbol, short_exchange, long_exchange,
                gross_apr, net_apr_30d, rt_cost_bps, payback_days,
                bottleneck_top5_usd, tradable, rejection_reason
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        self._conn.commit()
