"""Unit and integration tests for SentinelSol analyzer, schemas, RPC parser, DB, and API."""

from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.analyzer import analyze_pool
from app.clients import (
    SPL_TOKEN_PROGRAM,
    TOKEN_2022_PROGRAM,
    CoinGeckoOnchainClient,
    SolanaRpcClient,
)
from app.config import Settings
from app.db import SentinelDatabase
from app.main import create_app
from app.models import (
    AuthorityStatus,
    IntelligenceBrief,
    PoolSnapshot,
    SignalType,
    TradeSummary,
)
from app.scanner import AutonomousScanner

SAMPLE_POOL_ADDR = "7qbRF6YsyGuLUVs6Y1q64bdVrfe4ZcUUz1JRdoVNUJnm"
SAMPLE_MINT_ADDR = "So11111111111111111111111111111111111111112"
SAMPLE_AUTH_ADDR = "9WzDXwBbmkg8ZTbNMqUxvQRAyrZzDsGYdLVL9zYtAWWM"
SAMPLE_TS = datetime(2026, 12, 7, 9, 0, 0, tzinfo=timezone.utc)


def _assert_strictly_grounded(brief: IntelligenceBrief, snapshot: PoolSnapshot) -> None:
    expected_ts = snapshot.fetched_at.astimezone(timezone.utc).isoformat()
    assert snapshot.pool_address in brief.summary
    assert f"{snapshot.reserve_usd:.2f}" in brief.summary
    assert f"{snapshot.volume_24h_usd:.2f}" in brief.summary
    assert f"{snapshot.age_hours:.2f}" in brief.summary
    assert expected_ts in brief.summary
    assert brief.pool_address == snapshot.pool_address
    assert brief.reserve_usd == snapshot.reserve_usd
    assert brief.volume_24h_usd == snapshot.volume_24h_usd
    assert brief.age_hours == snapshot.age_hours
    assert brief.timestamp == expected_ts


def test_wash_volume_risk_classification() -> None:
    snapshot = PoolSnapshot(
        pool_address=SAMPLE_POOL_ADDR,
        pool_name="WASH / SOL",
        dex_id="raydium",
        base_token_address=SAMPLE_MINT_ADDR,
        base_token_symbol="WASH",
        base_token_name="Wash Token",
        reserve_usd=15_000.0,
        volume_24h_usd=300_000.0,
        price_change_24h_pct=12.5,
        age_hours=6.25,
        fetched_at=SAMPLE_TS,
        trade_summary=TradeSummary(
            sampled_trades_count=30,
            anomalous_trades_count=8,
            unique_traders_count=4,
            buys_count=15,
            sells_count=15,
            largest_trade_usd=25000.0,
        ),
    )

    briefs = analyze_pool(snapshot)
    signals = {b.signal_type for b in briefs}
    assert SignalType.WASH_VOLUME_RISK in signals
    wash_brief = next(b for b in briefs if b.signal_type == SignalType.WASH_VOLUME_RISK)
    assert wash_brief.severity == "critical"
    assert wash_brief.evidence.volume_to_reserve_ratio == 20.0
    assert wash_brief.evidence.anomalous_trades_count == 8
    _assert_strictly_grounded(wash_brief, snapshot)


def test_thin_liquidity_trap_classification() -> None:
    snapshot = PoolSnapshot(
        pool_address=SAMPLE_POOL_ADDR,
        pool_name="THIN / SOL",
        dex_id="orca",
        base_token_address=SAMPLE_MINT_ADDR,
        base_token_symbol="THIN",
        base_token_name="Thin Token",
        reserve_usd=8_500.0,
        volume_24h_usd=18_000.0,
        price_change_24h_pct=184.75,
        tx_count_24h=42,
        age_hours=96.0,
        fetched_at=SAMPLE_TS,
    )

    briefs = analyze_pool(snapshot)
    assert len(briefs) == 1
    brief = briefs[0]
    assert brief.signal_type == SignalType.THIN_LIQUIDITY_TRAP
    assert brief.severity == "high"
    assert "+184.75%" in brief.summary
    _assert_strictly_grounded(brief, snapshot)


def test_control_risk_via_solana_rpc_and_token2022() -> None:
    snapshot = PoolSnapshot(
        pool_address=SAMPLE_POOL_ADDR,
        pool_name="CTRL / USDC",
        dex_id="meteora",
        base_token_address=SAMPLE_MINT_ADDR,
        base_token_symbol="CTRL",
        base_token_name="Controlled Token",
        reserve_usd=120_000.0,
        volume_24h_usd=95_000.0,
        price_change_24h_pct=8.4,
        age_hours=240.0,
        fetched_at=SAMPLE_TS,
        authority_status=AuthorityStatus(
            mint_address=SAMPLE_MINT_ADDR,
            mint_authority=SAMPLE_AUTH_ADDR,
            freeze_authority=SAMPLE_AUTH_ADDR,
            is_mint_active=True,
            is_freeze_active=True,
            token_program=TOKEN_2022_PROGRAM,
            supply_ui_amount="1000000000",
            extensions=["permanentDelegate"],
            verified_via_rpc=True,
        ),
    )

    briefs = analyze_pool(snapshot)
    assert len(briefs) == 1
    brief = briefs[0]
    assert brief.signal_type == SignalType.CONTROL_RISK
    assert brief.severity == "critical"
    assert SAMPLE_AUTH_ADDR in brief.summary
    assert "permanentDelegate" in brief.summary
    assert brief.evidence.verified_via_rpc is True
    _assert_strictly_grounded(brief, snapshot)


def test_verified_momentum_classification() -> None:
    snapshot = PoolSnapshot(
        pool_address=SAMPLE_POOL_ADDR,
        pool_name="VERI / SOL",
        dex_id="raydium",
        base_token_address=SAMPLE_MINT_ADDR,
        base_token_symbol="VERI",
        base_token_name="Verified Momentum Token",
        reserve_usd=450_000.0,
        volume_24h_usd=210_000.0,
        price_change_24h_pct=19.3,
        age_hours=360.0,
        fetched_at=SAMPLE_TS,
        authority_status=AuthorityStatus(
            mint_address=SAMPLE_MINT_ADDR,
            mint_authority=None,
            freeze_authority=None,
            is_mint_active=False,
            is_freeze_active=False,
            token_program=SPL_TOKEN_PROGRAM,
            supply_ui_amount="50000000",
            verified_via_rpc=True,
        ),
    )

    briefs = analyze_pool(snapshot)
    assert len(briefs) == 1
    brief = briefs[0]
    assert brief.signal_type == SignalType.VERIFIED_MOMENTUM
    assert brief.severity == "low"
    assert brief.evidence.is_mint_active is False
    assert brief.evidence.is_freeze_active is False
    _assert_strictly_grounded(brief, snapshot)


def test_mature_pool_without_rpc_verification_does_not_emit_verified_momentum() -> None:
    snapshot = PoolSnapshot(
        pool_address=SAMPLE_POOL_ADDR,
        pool_name="UNVER / SOL",
        dex_id="raydium",
        base_token_address=SAMPLE_MINT_ADDR,
        base_token_symbol="UNVER",
        base_token_name="Unverified",
        reserve_usd=450_000.0,
        volume_24h_usd=210_000.0,
        price_change_24h_pct=10.0,
        age_hours=360.0,
        fetched_at=SAMPLE_TS,
        authority_status=None,
    )
    assert analyze_pool(snapshot) == []


def test_pydantic_validation_and_config_modes() -> None:
    with pytest.raises(ValidationError):
        PoolSnapshot(
            pool_address="not-a-valid-solana-address!",
            base_token_address=SAMPLE_MINT_ADDR,
            reserve_usd=1000.0,
            volume_24h_usd=1000.0,
            age_hours=10.0,
        )

    with pytest.raises(ValidationError):
        Settings(coingecko_api_mode="invalid_mode")  # type: ignore[arg-type]

    pro_cfg = Settings(coingecko_api_mode="pro", coingecko_api_key="cg-pro-secret")
    assert pro_cfg.coingecko_base_url == "https://pro-api.coingecko.com/api/v3/onchain"
    assert pro_cfg.coingecko_headers["x-cg-pro-api-key"] == "cg-pro-secret"

    demo_cfg = Settings(coingecko_api_mode="demo", coingecko_api_key="cg-demo-secret")
    assert demo_cfg.coingecko_base_url == "https://api.coingecko.com/api/v3/onchain"
    assert demo_cfg.coingecko_headers["x-cg-demo-api-key"] == "cg-demo-secret"

    pub_cfg = Settings(coingecko_api_mode="public", coingecko_api_key="")
    assert pub_cfg.coingecko_base_url == "https://api.geckoterminal.com/api/v2"
    assert "x-cg-pro-api-key" not in pub_cfg.coingecko_headers


def test_sqlite_persistence_and_deduplication(tmp_path) -> None:
    db = SentinelDatabase(tmp_path / "test_sentinel.db")
    snapshot = PoolSnapshot(
        pool_address=SAMPLE_POOL_ADDR,
        pool_name="THIN / SOL",
        dex_id="raydium",
        base_token_address=SAMPLE_MINT_ADDR,
        base_token_symbol="THIN",
        base_token_name="Thin Token",
        reserve_usd=12_000.0,
        volume_24h_usd=90_000.0,
        price_change_24h_pct=85.0,
        age_hours=12.0,
        fetched_at=SAMPLE_TS,
    )
    briefs = analyze_pool(snapshot)
    assert len(briefs) == 2  # WASH_VOLUME_RISK + THIN_LIQUIDITY_TRAP

    first_insert = db.save_briefs(briefs)
    second_insert = db.save_briefs(briefs)
    assert first_insert == 2
    assert second_insert == 0  # Deduplicated by fingerprint

    fetched, total = db.get_briefs()
    assert total == 2
    assert len(fetched) == 2

    only_wash, wash_total = db.get_briefs(signal_type=SignalType.WASH_VOLUME_RISK)
    assert wash_total == 1
    assert only_wash[0].signal_type == SignalType.WASH_VOLUME_RISK


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_solana_rpc_mint_verification_and_owner_guard() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        method = body["method"]
        if method == "getAccountInfo":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {
                        "context": {"slot": 300000000},
                        "value": {
                            "owner": SPL_TOKEN_PROGRAM,
                            "executable": False,
                            "lamports": 1461600,
                            "data": {
                                "program": "spl-token",
                                "parsed": {
                                    "type": "mint",
                                    "info": {
                                        "decimals": 6,
                                        "freezeAuthority": None,
                                        "isInitialized": True,
                                        "mintAuthority": SAMPLE_AUTH_ADDR,
                                        "supply": "1000000000",
                                    },
                                },
                            },
                        },
                    },
                },
            )
        if method == "getTokenSupply":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {
                        "context": {"slot": 300000000},
                        "value": {
                            "amount": "1000000000",
                            "decimals": 6,
                            "uiAmount": 1000.0,
                            "uiAmountString": "1000",
                        },
                    },
                },
            )
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        rpc = SolanaRpcClient("https://api.mainnet-beta.solana.com", http_client=client)
        status = await rpc.verify_mint_authorities(SAMPLE_MINT_ADDR)
        assert status.verified_via_rpc is True
        assert status.is_mint_active is True
        assert status.mint_authority == SAMPLE_AUTH_ADDR
        assert status.is_freeze_active is False
        assert status.supply_ui_amount == "1000"


@pytest.mark.anyio
async def test_fastapi_endpoints_and_scan_flow(tmp_path) -> None:
    def cg_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/trending_pools"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": f"solana_{SAMPLE_POOL_ADDR}",
                            "type": "pool",
                            "attributes": {
                                "address": SAMPLE_POOL_ADDR,
                                "name": "ALERT / SOL",
                                "dex_id": "raydium",
                                "reserve_in_usd": "10000.0",
                                "pool_created_at": "2026-12-07T07:00:00Z",
                                "volume_usd": {"h24": "180000.0"},
                                "price_change_percentage": {"h24": "92.5"},
                                "transactions": {"h24": {"buys": 120, "sells": 80}},
                            },
                            "relationships": {
                                "base_token": {"data": {"id": f"solana_{SAMPLE_MINT_ADDR}"}},
                                "quote_token": {"data": {"id": "solana_SOL"}},
                            },
                        }
                    ],
                    "included": [
                        {
                            "id": f"solana_{SAMPLE_MINT_ADDR}",
                            "type": "token",
                            "attributes": {
                                "address": SAMPLE_MINT_ADDR,
                                "name": "Alert Token",
                                "symbol": "ALERT",
                            },
                        }
                    ],
                },
            )
        if path.endswith("/new_pools") or path.endswith("/megafilter"):
            return httpx.Response(200, json={"data": [], "included": []})
        if path.endswith("/info"):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": f"solana_{SAMPLE_MINT_ADDR}",
                        "type": "token",
                        "attributes": {
                            "gt_score": 55.5,
                            "holders": {
                                "count": 420,
                                "distribution_percentage": {"top_10": 64.2},
                            },
                        },
                    }
                },
            )
        if path.endswith("/trades"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "t1",
                            "type": "trade",
                            "attributes": {
                                "tx_from_address": SAMPLE_AUTH_ADDR,
                                "kind": "buy",
                                "volume_in_usd": "1500.0",
                                "is_anomalous": True,
                            },
                        }
                    ]
                },
            )
        return httpx.Response(404)

    def rpc_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        if body["method"] == "getAccountInfo":
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {
                        "value": {
                            "owner": SPL_TOKEN_PROGRAM,
                            "data": {
                                "parsed": {
                                    "type": "mint",
                                    "info": {
                                        "decimals": 6,
                                        "mintAuthority": SAMPLE_AUTH_ADDR,
                                        "freezeAuthority": None,
                                    },
                                }
                            },
                        }
                    },
                },
            )
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": {"value": {"uiAmountString": "1000000", "decimals": 6}},
            },
        )

    settings = Settings(
        coingecko_api_mode="public",
        db_path=str(tmp_path / "api_test.db"),
    )
    db = SentinelDatabase(settings.db_path)

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(cg_handler)) as cg_http,
        httpx.AsyncClient(transport=httpx.MockTransport(rpc_handler)) as rpc_http,
    ):
        scanner = AutonomousScanner(
            settings=settings,
            db=db,
            cg_client=CoinGeckoOnchainClient(settings, http_client=cg_http),
            rpc_client=SolanaRpcClient(settings.solana_rpc_url, http_client=rpc_http),
        )
        app = create_app(
            settings=settings,
            db=db,
            scanner=scanner,
            enable_background_scanner=False,
        )

        with TestClient(app) as client:
            ui_resp = client.get("/")
            assert ui_resp.status_code == 200
            assert "Powered by CoinGecko API" in ui_resp.text
            assert "On-chain data provided by GeckoTerminal" in ui_resp.text
            assert ui_resp.headers["X-Content-Type-Options"] == "nosniff"
            assert ui_resp.headers["X-Frame-Options"] == "DENY"

            scan_resp = client.post("/api/scan")
            assert scan_resp.status_code == 200
            scan_data = scan_resp.json()
            assert scan_data["status"] == "completed"
            assert scan_data["scan"]["pools_discovered"] == 1
            assert scan_data["scan"]["briefs_persisted"] >= 2

            briefs_resp = client.get("/api/briefs")
            assert briefs_resp.status_code == 200
            briefs_data = briefs_resp.json()
            assert briefs_data["total"] >= 2

            health_resp = client.get("/health")
            assert health_resp.status_code == 200
            health_data = health_resp.json()
            assert health_data["status"] == "ok"
            assert health_data["total_briefs"] >= 2
