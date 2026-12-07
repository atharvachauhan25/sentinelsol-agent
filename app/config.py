"""Configuration management for SentinelSol."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

CoinGeckoMode = Literal["pro", "demo", "public"]


class Settings(BaseModel):
    """Runtime configuration loaded from environment variables."""

    coingecko_api_key: str = Field(
        default_factory=lambda: os.getenv("COINGECKO_API_KEY", "").strip()
    )
    coingecko_api_mode: CoinGeckoMode = Field(
        default_factory=lambda: os.getenv("COINGECKO_API_MODE", "public").strip().lower()  # type: ignore[arg-type]
    )
    solana_rpc_url: str = Field(
        default_factory=lambda: os.getenv(
            "SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com"
        ).strip()
    )
    scan_interval_seconds: int = Field(
        default_factory=lambda: int(os.getenv("SCAN_INTERVAL_SECONDS", "300"))
    )
    db_path: str = Field(
        default_factory=lambda: os.getenv(
            "SENTINEL_DB_PATH", str(BASE_DIR / "data" / "sentinel.db")
        ).strip()
    )
    max_enrich_pools: int = Field(
        default_factory=lambda: int(os.getenv("MAX_ENRICH_POOLS", "10"))
    )
    http_timeout_seconds: float = Field(
        default_factory=lambda: float(os.getenv("HTTP_TIMEOUT_SECONDS", "20.0"))
    )

    @field_validator("coingecko_api_mode", mode="before")
    @classmethod
    def _validate_mode(cls, value: str) -> CoinGeckoMode:
        normalized = str(value or "public").strip().lower()
        if normalized not in ("pro", "demo", "public"):
            raise ValueError(
                f"Invalid COINGECKO_API_MODE={value!r}. Expected 'pro', 'demo', or 'public'."
            )
        return normalized  # type: ignore[return-value]

    @field_validator("scan_interval_seconds")
    @classmethod
    def _validate_interval(cls, value: int) -> int:
        return max(30, value)

    @field_validator("max_enrich_pools")
    @classmethod
    def _validate_enrich_limit(cls, value: int) -> int:
        return max(1, min(30, value))

    @property
    def has_real_api_key(self) -> bool:
        """Return True if a non-placeholder CoinGecko API key is present."""
        key = self.coingecko_api_key
        return bool(key and key != "your_coingecko_key_here")

    @property
    def coingecko_base_url(self) -> str:
        """Return the base URL for CoinGecko Onchain or GeckoTerminal v2."""
        if self.coingecko_api_mode == "pro":
            return "https://pro-api.coingecko.com/api/v3/onchain"
        if self.coingecko_api_mode == "demo":
            return "https://api.coingecko.com/api/v3/onchain"
        return "https://api.geckoterminal.com/api/v2"

    @property
    def coingecko_headers(self) -> dict[str, str]:
        """Return authentication headers appropriate for the configured mode."""
        headers = {"Accept": "application/json"}
        if self.coingecko_api_mode == "pro" and self.has_real_api_key:
            headers["x-cg-pro-api-key"] = self.coingecko_api_key
        elif self.coingecko_api_mode == "demo" and self.has_real_api_key:
            headers["x-cg-demo-api-key"] = self.coingecko_api_key
        return headers


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
