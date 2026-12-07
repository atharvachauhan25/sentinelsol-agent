"""FastAPI server and lifecycle orchestration for SentinelSol."""

from __future__ import annotations

import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from fastapi import FastAPI, Query, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import Settings, get_settings
from app.db import SentinelDatabase
from app.models import (
    BriefsResponse,
    HealthResponse,
    ScanTriggerResponse,
    SignalType,
)
from app.scanner import AutonomousScanner

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
)
logger = logging.getLogger("sentinelsol.api")

STATIC_DIR = Path(__file__).resolve().parent / "static"


def create_app(
    settings: Optional[Settings] = None,
    db: Optional[SentinelDatabase] = None,
    scanner: Optional[AutonomousScanner] = None,
    enable_background_scanner: bool = True,
) -> FastAPI:
    """Create and configure the SentinelSol FastAPI application."""
    cfg = settings or get_settings()
    database = db or SentinelDatabase(cfg.db_path)
    agent_scanner = scanner or AutonomousScanner(settings=cfg, db=database)
    started_monotonic = time.monotonic()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        application.state.settings = cfg
        application.state.db = database
        application.state.scanner = agent_scanner
        application.state.started_monotonic = started_monotonic

        if enable_background_scanner:
            agent_scanner.start()
        try:
            yield
        finally:
            if enable_background_scanner:
                await agent_scanner.stop()

    application = FastAPI(
        title="SentinelSol",
        description="Autonomous Solana long-tail pool & anomaly research agent",
        version="1.0.0",
        lifespan=lifespan,
    )

    # Ensure state is available even if lifespan isn't entered in direct unit calls
    application.state.settings = cfg
    application.state.db = database
    application.state.scanner = agent_scanner
    application.state.started_monotonic = started_monotonic

    @application.middleware("http")
    async def add_security_headers(request: Request, call_next) -> Response:
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self'; "
            "style-src 'self'; "
            "img-src 'self' data:; "
            "connect-src 'self'; "
            "frame-ancestors 'none'; "
            "base-uri 'self'"
        )
        return response

    application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @application.get("/", include_in_schema=False)
    async def serve_dashboard() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @application.get("/api/briefs", response_model=BriefsResponse)
    async def get_briefs(
        signal_type: Optional[SignalType] = Query(default=None),
        search: Optional[str] = Query(default=None, max_length=100),
        limit: int = Query(default=50, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
    ) -> BriefsResponse:
        items, total = database.get_briefs(
            signal_type=signal_type,
            search=search,
            limit=limit,
            offset=offset,
        )
        return BriefsResponse(
            briefs=items,
            total=total,
            counts_by_signal=database.get_counts_by_signal(),
            last_scan=database.get_last_scan(),
        )

    @application.post("/api/scan", response_model=ScanTriggerResponse)
    async def trigger_scan() -> ScanTriggerResponse:
        if agent_scanner.scan_in_progress:
            return ScanTriggerResponse(
                status="busy",
                message="A scan cycle is already in progress.",
                scan=database.get_last_scan(),
            )
        scan_info = await agent_scanner.run_scan_cycle(trigger="manual")
        return ScanTriggerResponse(
            status=scan_info.status,
            message=(
                f"Discovered {scan_info.pools_discovered} pools, enriched "
                f"{scan_info.pools_enriched}, persisted {scan_info.briefs_persisted} new briefs."
                if scan_info.status == "completed"
                else f"Scan finished with error: {scan_info.error_message or 'unknown'}"
            ),
            scan=scan_info,
        )

    @application.get("/health", response_model=HealthResponse)
    async def health() -> HealthResponse:
        last_scan = database.get_last_scan()
        rpc_host = urlparse(cfg.solana_rpc_url).netloc or cfg.solana_rpc_url
        status = "degraded" if (last_scan and last_scan.status == "error") else "ok"
        return HealthResponse(
            status=status,
            coingecko_mode=agent_scanner.cg_client.effective_mode,
            solana_rpc_host=rpc_host,
            scanner_running=agent_scanner.is_running,
            scan_in_progress=agent_scanner.scan_in_progress,
            scan_interval_seconds=cfg.scan_interval_seconds,
            total_briefs=database.get_total_briefs(),
            last_scan=last_scan,
            uptime_seconds=round(time.monotonic() - started_monotonic, 2),
            timestamp=datetime.now(timezone.utc).isoformat(),
        )

    return application


app = create_app()
