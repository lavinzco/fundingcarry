# FundingCarry — Cross-PerpDEX Funding Rate Arbitrage System (Phase 1)

Phase 1 read-only multi-venue funding monitor, opportunity scanner, hysteresis paper-trading rebalancer, risk monitor, and Rich terminal dashboard.

## Configured Venues (Initial 6)
- `bulk` — Primary low-spread RWA/equity short leg (`https://mainnet-api1.bulk.trade/api/v1`)
- `ondo` — High-carry RWA/commodity leg (`https://api.ondoperps.xyz`), strict null-funding & mark/index validation
- `qfex` — Low/zero funding RWA/equity leg (`wss://mds.qfex.com` + REST), tail spread spike filter
- `arcus` — Broad crypto + equity CLOB (`https://api.arcus.xyz/v1/markets`)
- `txflow` — **Observe-only by default** (`enabled_for_trading: false`, `unit_verified: false`) until funding unit magnitude is verified
- `entropy` — HIP-3 builder-deployed venue on Hyperliquid L1 (`https://api.hyperliquid.xyz/info`, `dex: "io"`)

## Quick Start

```powershell
# 1. Create virtual environment & install
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"

# 2. Run offline synthetic demo (models real 11-28~12-12 patterns + regime flip)
python -m fundingcarry.main --mode demo --interval 2

# 3. Run single non-interactive demo snapshot
python -m fundingcarry.main --mode demo --ticks 6 --interval 0.05 --no-db

# 4. Run live public API monitor + paper trading ledger
python -m fundingcarry.main --mode live --interval 5

# 5. Run unit tests
pytest -v
```

## Configuration
Edit `config/fees_and_limits.yaml` to update:
- Actual Maker/Taker fee tiers once confirmed (currently placeholder defaults)
- Capital (`$5,000`), target leverage (`2.0x`), pair/venue notional caps, and `clip_usd` (`$1,000`)
- Hysteresis thresholds (`entry_apr`, `exit_apr`, `exit_confirm_minutes`, `switch_payback_days`)
- Venue `enabled_for_trading` / `unit_verified` flags
