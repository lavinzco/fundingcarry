"""Adapter registry mapping exchange names to concrete or demo adapters."""

from __future__ import annotations

from fundingcarry.adapters.arcus import ArcusAdapter
from fundingcarry.adapters.base import BaseExchangeAdapter
from fundingcarry.adapters.bulk import BulkAdapter
from fundingcarry.adapters.entropy import EntropyAdapter
from fundingcarry.adapters.mock_feed import MockExchangeAdapter
from fundingcarry.adapters.ondo import OndoAdapter
from fundingcarry.adapters.qfex import QfexAdapter
from fundingcarry.adapters.txflow import TxFlowAdapter
from fundingcarry.config import AppConfig

LIVE_ADAPTER_MAP: dict[str, type[BaseExchangeAdapter]] = {
    "bulk": BulkAdapter,
    "ondo": OndoAdapter,
    "qfex": QfexAdapter,
    "arcus": ArcusAdapter,
    "txflow": TxFlowAdapter,
    "entropy": EntropyAdapter,
}


def build_adapters(cfg: AppConfig, mode: str = "live") -> list[BaseExchangeAdapter]:
    """Instantiate adapters for all enabled exchanges in config."""
    adapters: list[BaseExchangeAdapter] = []
    for name, ex_cfg in cfg.exchanges.items():
        if not ex_cfg.enabled:
            continue
        if mode == "demo":
            adapters.append(MockExchangeAdapter(ex_cfg))
            continue
        cls = LIVE_ADAPTER_MAP.get(name)
        if cls is None:
            raise ValueError(f"Unsupported exchange adapter: {name}")
        adapters.append(cls(ex_cfg))
    return adapters
