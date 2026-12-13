"""Configuration loader for fees_and_limits.yaml with market-category fee resolution."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class FeeTier:
    maker_fee_bps: float
    taker_fee_bps: float


@dataclass(frozen=True)
class PortfolioConfig:
    total_capital_usd: float = 5000.0
    target_leverage: float = 2.0
    max_gross_notional_usd: float = 10000.0
    max_pair_notional_usd: float = 2000.0
    max_exchange_notional_usd: float = 4500.0
    min_pair_notional_usd: float = 300.0
    clip_usd: float = 1000.0
    max_depth_participation: float = 0.25


@dataclass(frozen=True)
class ScannerConfig:
    max_mid_price_deviation: float = 0.01
    min_bottleneck_top5_usd: float = 5000.0
    max_rt_cost_bps: float = 35.0
    max_payback_days: float = 3.5
    rolling_window_samples: int = 12
    max_basis_deviation: float = 0.015
    settlement_avoid_minutes: float = 3.0


@dataclass(frozen=True)
class RebalancerConfig:
    entry_apr: float = 0.25
    entry_max_payback_days: float = 3.0
    exit_apr: float = 0.05
    exit_confirm_minutes: float = 15.0
    exit_on_negative_carry: bool = True
    switch_payback_days: float = 2.0
    min_switch_apr_gain: float = 0.08
    max_concurrent_pairs: int = 4


@dataclass(frozen=True)
class RiskConfig:
    max_data_age_seconds: float = 30.0
    max_net_delta_ratio: float = 0.03
    min_margin_ratio: float = 0.20
    max_daily_drawdown_pct: float = 0.03
    max_basis_jump_bps: float = 100.0


@dataclass(frozen=True)
class RuntimeConfig:
    poll_interval_seconds: float = 5.0
    db_path: str = "data/fundingcarry.db"
    top_n_display: int = 15


@dataclass(frozen=True)
class ExchangeConfig:
    name: str
    enabled: bool = True
    enabled_for_trading: bool = True
    unit_verified: bool = True
    settlement_interval_hours: float = 1.0
    funding_unit_divisor: float = 1.0
    maker_fee_bps: float = 1.5
    taker_fee_bps: float = 4.5
    referral_discount_pct: float = 0.0
    fee_tiers: dict[str, FeeTier] = field(default_factory=dict)
    max_leverage: float = 10.0
    min_order_usd: float = 25.0
    base_url: str = ""
    ws_url: str = ""
    rate_limit_rps: float = 5.0
    require_valid_mark_index: bool = False
    max_spread_bps: float | None = None
    hip3_dex: str = ""
    notes: str = ""

    def fee_bps_for_category(self, category: str, is_maker: bool = False) -> float:
        """Resolve maker/taker fee (bps) for a given market category, applying referral discount."""
        tier = self.fee_tiers.get(category)
        if tier is not None:
            base = tier.maker_fee_bps if is_maker else tier.taker_fee_bps
        else:
            base = self.maker_fee_bps if is_maker else self.taker_fee_bps

        # Referral discounts apply only to positive fees (and never to Ondo private_market)
        if base > 0 and self.referral_discount_pct > 0:
            if not (self.name == "ondo" and category == "private_market"):
                base = base * (1.0 - self.referral_discount_pct)
        return base


@dataclass(frozen=True)
class AppConfig:
    portfolio: PortfolioConfig = field(default_factory=PortfolioConfig)
    scanner: ScannerConfig = field(default_factory=ScannerConfig)
    rebalancer: RebalancerConfig = field(default_factory=RebalancerConfig)
    risk: RiskConfig = field(default_factory=RiskConfig)
    runtime: RuntimeConfig = field(default_factory=RuntimeConfig)
    exchanges: dict[str, ExchangeConfig] = field(default_factory=dict)
    symbol_category_map: dict[str, str] = field(default_factory=dict)

    def get_symbol_category(self, symbol: str) -> str:
        """Return canonical market category (equity/index/commodity/private_market/pre_listing/crypto)."""
        return self.symbol_category_map.get(symbol.upper(), "crypto")

    def get_fee_bps(self, exchange: str, symbol: str, is_maker: bool = False) -> float:
        """Return effective maker or taker fee (bps) for (exchange, symbol)."""
        ex = self.exchanges.get(exchange)
        if ex is None:
            return 2.0 if is_maker else 5.0
        category = self.get_symbol_category(symbol)
        return ex.fee_bps_for_category(category, is_maker=is_maker)


def _filter_fields(cls: type, data: dict[str, Any]) -> dict[str, Any]:
    valid = set(cls.__dataclass_fields__.keys())
    return {k: v for k, v in (data or {}).items() if k in valid}


def load_config(path: str | Path = "config/fees_and_limits.yaml") -> AppConfig:
    cfg_path = Path(path)
    with cfg_path.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}

    symbol_category_map: dict[str, str] = {}
    for category, syms in (raw.get("symbol_categories") or {}).items():
        if isinstance(syms, list):
            for sym in syms:
                symbol_category_map[str(sym).upper()] = str(category)

    exchanges: dict[str, ExchangeConfig] = {}
    for name, ex_raw in (raw.get("exchanges") or {}).items():
        ex_dict = dict(ex_raw or {})
        ex_dict["name"] = name
        raw_tiers = ex_dict.pop("fee_tiers", None) or {}
        parsed_tiers: dict[str, FeeTier] = {}
        for cat, t_val in raw_tiers.items():
            if isinstance(t_val, dict):
                parsed_tiers[str(cat)] = FeeTier(
                    maker_fee_bps=float(t_val.get("maker_fee_bps", ex_dict.get("maker_fee_bps", 1.5))),
                    taker_fee_bps=float(t_val.get("taker_fee_bps", ex_dict.get("taker_fee_bps", 4.5))),
                )
        filtered = _filter_fields(ExchangeConfig, ex_dict)
        filtered["fee_tiers"] = parsed_tiers
        exchanges[name] = ExchangeConfig(**filtered)

    return AppConfig(
        portfolio=PortfolioConfig(**_filter_fields(PortfolioConfig, raw.get("portfolio", {}))),
        scanner=ScannerConfig(**_filter_fields(ScannerConfig, raw.get("scanner", {}))),
        rebalancer=RebalancerConfig(**_filter_fields(RebalancerConfig, raw.get("rebalancer", {}))),
        risk=RiskConfig(**_filter_fields(RiskConfig, raw.get("risk", {}))),
        runtime=RuntimeConfig(**_filter_fields(RuntimeConfig, raw.get("runtime", {}))),
        exchanges=exchanges,
        symbol_category_map=symbol_category_map,
    )
