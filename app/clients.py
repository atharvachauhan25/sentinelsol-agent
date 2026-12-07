"""Async HTTP clients for CoinGecko Onchain API (GeckoTerminal) and Solana RPC."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any, Optional

import httpx

from app.config import Settings
from app.models import (
    SOLANA_ADDRESS_RE,
    AuthorityStatus,
    PoolSnapshot,
    TradeSummary,
    sanitize_text,
)

logger = logging.getLogger("sentinelsol.clients")

SPL_TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
VALID_TOKEN_PROGRAMS = {SPL_TOKEN_PROGRAM, TOKEN_2022_PROGRAM}


def _safe_float(value: Any, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        parsed = float(value)
        return parsed if parsed == parsed else default  # guard NaN
    except (TypeError, ValueError):
        return default


def _safe_int(value: Any, default: int = 0) -> int:
    if value is None or value == "":
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _parse_iso_datetime(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        normalized = value.replace("Z", "+00:00")
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _strip_network_prefix(identifier: Optional[str]) -> str:
    if not identifier:
        return ""
    if "_" in identifier:
        return identifier.split("_", 1)[1].strip()
    return identifier.strip()


class CoinGeckoOnchainClient:
    """Async client supporting CoinGecko Pro, Demo, and public GeckoTerminal fallback."""

    PUBLIC_FALLBACK_URL = "https://api.geckoterminal.com/api/v2"

    def __init__(
        self,
        settings: Settings,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self.settings = settings
        self._external_client = http_client

    @property
    def effective_mode(self) -> str:
        """Use public GeckoTerminal fallback if pro/demo is selected without a real key."""
        if (
            self.settings.coingecko_api_mode in ("pro", "demo")
            and not self.settings.has_real_api_key
        ):
            return "public"
        return self.settings.coingecko_api_mode

    @property
    def base_url(self) -> str:
        if self.effective_mode == "public":
            return self.PUBLIC_FALLBACK_URL
        return self.settings.coingecko_base_url

    @property
    def headers(self) -> dict[str, str]:
        if self.effective_mode == "public":
            return {"Accept": "application/json"}
        return self.settings.coingecko_headers

    async def _get_json(
        self, path: str, params: Optional[dict[str, Any]] = None
    ) -> Optional[dict[str, Any]]:
        url = f"{self.base_url}{path}"
        close_after = False
        client = self._external_client
        if client is None:
            client = httpx.AsyncClient(timeout=self.settings.http_timeout_seconds)
            close_after = True

        try:
            resp = await client.get(url, headers=self.headers, params=params)
            if resp.status_code in (401, 403, 404):
                logger.info(
                    "Endpoint %s returned HTTP %s in mode=%s",
                    path,
                    resp.status_code,
                    self.effective_mode,
                )
                return None
            if resp.status_code == 429:
                logger.warning("Rate limited (429) on %s", path)
                return None
            resp.raise_for_status()
            payload = resp.json()
            return payload if isinstance(payload, dict) else None
        except httpx.HTTPError as exc:
            logger.warning("HTTP error fetching %s: %s", path, exc)
            return None
        finally:
            if close_after:
                await client.aclose()

    async def fetch_trending_pools(self) -> list[PoolSnapshot]:
        """Fetch trending Solana pools."""
        path = "/networks/solana/trending_pools"
        payload = await self._get_json(
            path, params={"include": "base_token,quote_token,dex"}
        )
        return self._parse_pool_list(payload, source_endpoint=path)

    async def fetch_new_pools(self) -> list[PoolSnapshot]:
        """Fetch newly created Solana pools."""
        path = "/networks/solana/new_pools"
        payload = await self._get_json(
            path, params={"include": "base_token,quote_token,dex"}
        )
        return self._parse_pool_list(payload, source_endpoint=path)

    async def fetch_megafilter_pools(self) -> list[PoolSnapshot]:
        """Fetch Solana pools via CoinGecko Pro /pools/megafilter (falls back gracefully)."""
        path = "/pools/megafilter"
        if self.effective_mode == "public":
            return []
        payload = await self._get_json(
            path,
            params={
                "networks": "solana",
                "include": "base_token,quote_token,dex",
                "sort": "h24_volume_usd_desc",
                "page": 1,
            },
        )
        return self._parse_pool_list(payload, source_endpoint=path)

    async def fetch_token_info(self, token_address: str) -> dict[str, Any]:
        """Fetch token metadata, holder distribution, GT score, and authority hints."""
        if not SOLANA_ADDRESS_RE.match(token_address):
            return {}
        path = f"/networks/solana/tokens/{token_address}/info"
        payload = await self._get_json(path)
        if not payload:
            return {}
        data = payload.get("data")
        if not isinstance(data, dict):
            return {}
        attrs = data.get("attributes")
        return attrs if isinstance(attrs, dict) else {}

    async def fetch_pool_trades(
        self, pool_address: str, per_page: int = 30
    ) -> list[dict[str, Any]]:
        """Fetch recent trades for a Solana pool (up to 30)."""
        if not SOLANA_ADDRESS_RE.match(pool_address):
            return []
        path = f"/networks/solana/pools/{pool_address}/trades"
        params: dict[str, Any] = {}
        if self.effective_mode == "pro":
            params["per_page"] = per_page
            params["include_anomalous"] = "true"
        payload = await self._get_json(path, params=params or None)
        if payload is None and params:
            # Retry without Analyst-only parameters if plan rejects them
            payload = await self._get_json(path)
        if not payload:
            return []
        rows = payload.get("data")
        if not isinstance(rows, list):
            return []
        return rows[:per_page]

    @staticmethod
    def summarize_trades(trades: list[dict[str, Any]]) -> TradeSummary:
        """Aggregate trade statistics from raw CoinGecko/GeckoTerminal trade records."""
        if not trades:
            return TradeSummary()
        traders: set[str] = set()
        anomalous = 0
        buys = 0
        sells = 0
        largest = 0.0

        for row in trades:
            attrs = row.get("attributes") if isinstance(row, dict) else None
            if not isinstance(attrs, dict):
                continue
            trader = attrs.get("tx_from_address")
            if isinstance(trader, str) and trader:
                traders.add(trader)
            if attrs.get("is_anomalous") is True:
                anomalous += 1
            kind = str(attrs.get("kind", "")).lower()
            if kind == "buy":
                buys += 1
            elif kind == "sell":
                sells += 1
            vol = _safe_float(attrs.get("volume_in_usd"), 0.0)
            if vol > largest:
                largest = vol

        return TradeSummary(
            sampled_trades_count=len(trades),
            anomalous_trades_count=anomalous,
            unique_traders_count=len(traders),
            buys_count=buys,
            sells_count=sells,
            largest_trade_usd=round(largest, 2),
        )

    def _parse_pool_list(
        self, payload: Optional[dict[str, Any]], source_endpoint: str
    ) -> list[PoolSnapshot]:
        if not payload:
            return []
        data = payload.get("data")
        if not isinstance(data, list):
            return []

        included_map: dict[str, dict[str, Any]] = {}
        for item in payload.get("included") or []:
            if isinstance(item, dict) and item.get("id"):
                included_map[str(item["id"])] = item.get("attributes") or {}

        now = datetime.now(timezone.utc)
        snapshots: list[PoolSnapshot] = []

        for item in data:
            if not isinstance(item, dict):
                continue
            attrs = item.get("attributes") or {}
            rels = item.get("relationships") or {}

            pool_address = str(attrs.get("address") or _strip_network_prefix(item.get("id"))).strip()
            base_id = str(((rels.get("base_token") or {}).get("data") or {}).get("id") or "")
            quote_id = str(((rels.get("quote_token") or {}).get("data") or {}).get("id") or "")
            dex_rel_id = str(((rels.get("dex") or {}).get("data") or {}).get("id") or "")

            base_attrs = included_map.get(base_id, {})
            quote_attrs = included_map.get(quote_id, {})

            base_address = str(base_attrs.get("address") or _strip_network_prefix(base_id)).strip()
            if not SOLANA_ADDRESS_RE.match(pool_address) or not SOLANA_ADDRESS_RE.match(base_address):
                continue

            pool_name = sanitize_text(attrs.get("name"), max_len=80)
            name_parts = [p.strip() for p in pool_name.split("/")] if "/" in pool_name else []
            base_symbol = sanitize_text(
                base_attrs.get("symbol") or (name_parts[0] if name_parts else "UNKNOWN"),
                max_len=32,
            ) or "UNKNOWN"
            base_name = sanitize_text(base_attrs.get("name") or base_symbol, max_len=64) or base_symbol
            quote_symbol = sanitize_text(
                quote_attrs.get("symbol") or (name_parts[1] if len(name_parts) > 1 else "SOL"),
                max_len=32,
            ) or "SOL"
            dex_id = sanitize_text(attrs.get("dex_id") or dex_rel_id or "unknown", max_len=40)

            volume_obj = attrs.get("volume_usd") or {}
            price_change_obj = attrs.get("price_change_percentage") or {}
            tx_h24 = (attrs.get("transactions") or {}).get("h24") or {}

            buys_24h = _safe_int(tx_h24.get("buys"), 0)
            sells_24h = _safe_int(tx_h24.get("sells"), 0)
            created_at = _parse_iso_datetime(attrs.get("pool_created_at"))
            if created_at is not None:
                age_hours = max(0.0, round((now - created_at).total_seconds() / 3600.0, 2))
            else:
                age_hours = 0.0

            reserve_usd = max(0.0, _safe_float(attrs.get("reserve_in_usd"), 0.0))
            volume_24h_usd = max(0.0, _safe_float(volume_obj.get("h24"), 0.0))
            price_change_24h_pct = _safe_float(price_change_obj.get("h24"), 0.0)
            base_price = _safe_float(attrs.get("base_token_price_usd"), -1.0)
            fdv = _safe_float(attrs.get("fdv_usd"), -1.0)

            snapshots.append(
                PoolSnapshot(
                    pool_address=pool_address,
                    pool_name=pool_name or f"{base_symbol} / {quote_symbol}",
                    dex_id=dex_id,
                    base_token_address=base_address,
                    base_token_symbol=base_symbol,
                    base_token_name=base_name,
                    quote_token_symbol=quote_symbol,
                    reserve_usd=round(reserve_usd, 2),
                    volume_24h_usd=round(volume_24h_usd, 2),
                    price_change_24h_pct=round(price_change_24h_pct, 2),
                    base_token_price_usd=base_price if base_price >= 0 else None,
                    fdv_usd=fdv if fdv >= 0 else None,
                    tx_count_24h=buys_24h + sells_24h,
                    buys_24h=buys_24h,
                    sells_24h=sells_24h,
                    pool_created_at=created_at,
                    age_hours=age_hours,
                    fetched_at=now,
                    source_endpoints=[source_endpoint],
                )
            )

        return snapshots


class SolanaRpcClient:
    """Read-only Solana JSON-RPC 2.0 client for live SPL Token / Token-2022 mint verification."""

    def __init__(
        self,
        rpc_url: str,
        timeout_seconds: float = 15.0,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self.rpc_url = rpc_url
        self.timeout_seconds = timeout_seconds
        self._external_client = http_client

    async def _rpc_call(self, method: str, params: list[Any]) -> Optional[dict[str, Any]]:
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        close_after = False
        client = self._external_client
        if client is None:
            client = httpx.AsyncClient(timeout=self.timeout_seconds)
            close_after = True

        try:
            resp = await client.post(
                self.rpc_url,
                json=payload,
                headers={"Content-Type": "application/json"},
            )
            if resp.status_code == 429:
                logger.warning("Solana RPC rate-limited (429) on %s", method)
                return None
            resp.raise_for_status()
            body = resp.json()
            if not isinstance(body, dict):
                return None
            if "error" in body:
                logger.warning("Solana RPC error on %s: %s", method, body["error"])
                return None
            return body
        except httpx.HTTPError as exc:
            logger.warning("Solana RPC HTTP error on %s: %s", method, exc)
            return None
        finally:
            if close_after:
                await client.aclose()

    async def verify_mint_authorities(self, mint_address: str) -> AuthorityStatus:
        """Query getAccountInfo (jsonParsed) and getTokenSupply to verify live authorities."""
        if not SOLANA_ADDRESS_RE.match(mint_address):
            raise ValueError(f"Invalid Solana mint address: {mint_address!r}")

        account_resp = await self._rpc_call(
            "getAccountInfo", [mint_address, {"encoding": "jsonParsed"}]
        )
        supply_resp = await self._rpc_call("getTokenSupply", [mint_address])

        supply_ui_amount: Optional[str] = None
        supply_decimals: Optional[int] = None
        if supply_resp:
            supply_val = (supply_resp.get("result") or {}).get("value") or {}
            if isinstance(supply_val, dict):
                ui_str = supply_val.get("uiAmountString")
                if ui_str is not None:
                    supply_ui_amount = str(ui_str)
                if isinstance(supply_val.get("decimals"), int):
                    supply_decimals = supply_val["decimals"]

        if not account_resp:
            return AuthorityStatus(
                mint_address=mint_address,
                supply_ui_amount=supply_ui_amount,
                decimals=supply_decimals,
                verified_via_rpc=False,
                rpc_error="getAccountInfo failed or rate-limited",
            )

        value = (account_resp.get("result") or {}).get("value")
        if not isinstance(value, dict):
            return AuthorityStatus(
                mint_address=mint_address,
                supply_ui_amount=supply_ui_amount,
                decimals=supply_decimals,
                verified_via_rpc=False,
                rpc_error="Mint account not found on RPC",
            )

        owner = value.get("owner")
        if owner not in VALID_TOKEN_PROGRAMS:
            return AuthorityStatus(
                mint_address=mint_address,
                token_program=str(owner) if owner else None,
                supply_ui_amount=supply_ui_amount,
                decimals=supply_decimals,
                verified_via_rpc=False,
                rpc_error=f"Unexpected account owner: {owner}",
            )

        data_obj = value.get("data") or {}
        parsed_obj = data_obj.get("parsed") if isinstance(data_obj, dict) else None
        if not isinstance(parsed_obj, dict) or parsed_obj.get("type") != "mint":
            return AuthorityStatus(
                mint_address=mint_address,
                token_program=owner,
                supply_ui_amount=supply_ui_amount,
                decimals=supply_decimals,
                verified_via_rpc=False,
                rpc_error="Account data is not a parsed SPL mint",
            )

        info = parsed_obj.get("info") or {}
        mint_auth = info.get("mintAuthority")
        freeze_auth = info.get("freezeAuthority")
        decimals = info.get("decimals") if isinstance(info.get("decimals"), int) else supply_decimals

        ext_names: list[str] = []
        raw_extensions = info.get("extensions")
        if isinstance(raw_extensions, list):
            for ext in raw_extensions:
                if isinstance(ext, dict) and ext.get("extension"):
                    ext_names.append(str(ext["extension"]))

        return AuthorityStatus(
            mint_address=mint_address,
            mint_authority=str(mint_auth) if mint_auth else None,
            freeze_authority=str(freeze_auth) if freeze_auth else None,
            is_mint_active=bool(mint_auth),
            is_freeze_active=bool(freeze_auth),
            token_program=owner,
            supply_ui_amount=supply_ui_amount,
            decimals=decimals,
            extensions=ext_names,
            verified_via_rpc=True,
        )
