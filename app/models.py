"""Pydantic data models for SentinelSol."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator

SOLANA_ADDRESS_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")


def sanitize_text(value: Optional[str], max_len: int = 120) -> str:
    """Strip control characters and bound length for untrusted on-chain strings."""
    if not value:
        return ""
    cleaned = "".join(ch for ch in str(value) if ch.isprintable() and ch not in "\r\n\t")
    return cleaned.strip()[:max_len]


class SignalType(str, Enum):
    """Supported grounded intelligence signal classifications."""

    WASH_VOLUME_RISK = "WASH_VOLUME_RISK"
    THIN_LIQUIDITY_TRAP = "THIN_LIQUIDITY_TRAP"
    CONTROL_RISK = "CONTROL_RISK"
    VERIFIED_MOMENTUM = "VERIFIED_MOMENTUM"


SeverityLevel = Literal["critical", "high", "medium", "low"]


class AuthorityStatus(BaseModel):
    """Solana SPL Token / Token-2022 mint authority verification result."""

    mint_address: str
    mint_authority: Optional[str] = None
    freeze_authority: Optional[str] = None
    is_mint_active: bool = False
    is_freeze_active: bool = False
    token_program: Optional[str] = None
    supply_ui_amount: Optional[str] = None
    decimals: Optional[int] = None
    extensions: list[str] = Field(default_factory=list)
    verified_via_rpc: bool = False
    rpc_error: Optional[str] = None

    @field_validator("mint_address")
    @classmethod
    def _validate_mint(cls, value: str) -> str:
        if not SOLANA_ADDRESS_RE.match(value):
            raise ValueError(f"Invalid Solana mint address: {value!r}")
        return value


class TradeSummary(BaseModel):
    """Aggregated summary from fetched recent pool trades."""

    sampled_trades_count: int = 0
    anomalous_trades_count: int = 0
    unique_traders_count: int = 0
    buys_count: int = 0
    sells_count: int = 0
    largest_trade_usd: float = 0.0


class PoolSnapshot(BaseModel):
    """Raw grounded pool telemetry fetched from CoinGecko/GeckoTerminal and Solana RPC."""

    pool_address: str
    pool_name: str = ""
    dex_id: str = "unknown"
    base_token_address: str
    base_token_symbol: str = "UNKNOWN"
    base_token_name: str = "Unknown Token"
    quote_token_symbol: str = "SOL"
    reserve_usd: float = Field(ge=0.0)
    volume_24h_usd: float = Field(ge=0.0)
    price_change_24h_pct: float = 0.0
    base_token_price_usd: Optional[float] = None
    fdv_usd: Optional[float] = None
    tx_count_24h: int = Field(default=0, ge=0)
    buys_24h: int = Field(default=0, ge=0)
    sells_24h: int = Field(default=0, ge=0)
    pool_created_at: Optional[datetime] = None
    age_hours: float = Field(ge=0.0)
    fetched_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    source_endpoints: list[str] = Field(default_factory=list)
    gt_score: Optional[float] = None
    top_10_holders_pct: Optional[float] = None
    holders_count: Optional[int] = None
    authority_status: Optional[AuthorityStatus] = None
    trade_summary: Optional[TradeSummary] = None
    token_info_mint_authority: Optional[str] = None
    token_info_freeze_authority: Optional[str] = None

    @field_validator("pool_address", "base_token_address")
    @classmethod
    def _validate_solana_address(cls, value: str) -> str:
        cleaned = value.strip()
        if not SOLANA_ADDRESS_RE.match(cleaned):
            raise ValueError(f"Invalid Solana address: {value!r}")
        return cleaned

    @field_validator("pool_name", "base_token_symbol", "base_token_name", "quote_token_symbol")
    @classmethod
    def _sanitize_names(cls, value: str) -> str:
        return sanitize_text(value, max_len=80)


class GroundedEvidence(BaseModel):
    """Exact fetched metrics backing an intelligence brief (zero fabricated values)."""

    pool_address: str
    token_address: str
    reserve_usd: float
    volume_24h_usd: float
    volume_to_reserve_ratio: float
    price_change_24h_pct: float
    age_hours: float
    timestamp: str
    tx_count_24h: int = 0
    sampled_trades_count: int = 0
    anomalous_trades_count: int = 0
    unique_traders_count: int = 0
    mint_authority: Optional[str] = None
    freeze_authority: Optional[str] = None
    is_mint_active: Optional[bool] = None
    is_freeze_active: Optional[bool] = None
    token_program: Optional[str] = None
    supply_ui_amount: Optional[str] = None
    verified_via_rpc: bool = False
    top_10_holders_pct: Optional[float] = None
    gt_score: Optional[float] = None
    source_endpoints: list[str] = Field(default_factory=list)


class IntelligenceBrief(BaseModel):
    """Persisted intelligence brief emitted by the grounded anomaly engine."""

    id: Optional[int] = None
    fingerprint: str
    pool_address: str
    token_address: str
    token_symbol: str
    token_name: str
    pool_name: str
    dex_id: str
    signal_type: SignalType
    severity: SeverityLevel
    summary: str
    reserve_usd: float
    volume_24h_usd: float
    age_hours: float
    timestamp: str
    evidence: GroundedEvidence
    created_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class ScanRunInfo(BaseModel):
    """Metadata for an autonomous or manual scan cycle."""

    id: Optional[int] = None
    trigger: Literal["autonomous", "manual"]
    status: Literal["running", "completed", "error"]
    started_at: str
    finished_at: Optional[str] = None
    pools_discovered: int = 0
    pools_enriched: int = 0
    briefs_generated: int = 0
    briefs_persisted: int = 0
    api_mode: str = "public"
    error_message: Optional[str] = None


class BriefsResponse(BaseModel):
    """API response for GET /api/briefs."""

    briefs: list[IntelligenceBrief]
    total: int
    counts_by_signal: dict[str, int]
    last_scan: Optional[ScanRunInfo] = None


class ScanTriggerResponse(BaseModel):
    """API response for POST /api/scan."""

    status: str
    message: str
    scan: Optional[ScanRunInfo] = None


class HealthResponse(BaseModel):
    """API response for GET /health."""

    status: Literal["ok", "degraded"]
    service: str = "SentinelSol"
    version: str = "1.0.0"
    coingecko_mode: str
    solana_rpc_host: str
    scanner_running: bool
    scan_in_progress: bool
    scan_interval_seconds: int
    total_briefs: int
    last_scan: Optional[ScanRunInfo] = None
    uptime_seconds: float
    timestamp: str
    extra: dict[str, Any] = Field(default_factory=dict)
