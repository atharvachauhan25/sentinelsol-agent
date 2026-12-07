"""Autonomous background scanner orchestrating CoinGecko + Solana RPC telemetry."""

from __future__ import annotations

import asyncio
import logging
from typing import Optional

from app.analyzer import analyze_pool
from app.clients import CoinGeckoOnchainClient, SolanaRpcClient, _safe_float, _safe_int
from app.config import Settings
from app.db import SentinelDatabase
from app.models import IntelligenceBrief, PoolSnapshot, ScanRunInfo

logger = logging.getLogger("sentinelsol.scanner")


def _candidate_priority(pool: PoolSnapshot) -> float:
    """Rank discovered pools so high-anomaly and high-liquidity targets are enriched first."""
    ratio = (
        pool.volume_24h_usd / pool.reserve_usd
        if pool.reserve_usd > 0
        else (100.0 if pool.volume_24h_usd > 0 else 0.0)
    )
    score = 0.0
    if pool.age_hours <= 72.0 and ratio >= 5.0:
        score += 100.0 + min(ratio, 50.0)
    if pool.reserve_usd < 25_000.0 and abs(pool.price_change_24h_pct) >= 50.0:
        score += 80.0 + min(abs(pool.price_change_24h_pct), 200.0) / 10.0
    if pool.age_hours >= 72.0 and pool.reserve_usd >= 50_000.0 and pool.volume_24h_usd >= 25_000.0:
        score += 60.0
    score += min(pool.volume_24h_usd / 100_000.0, 25.0)
    return score


class AutonomousScanner:
    """Runs autonomous periodic scans and on-demand scan cycles safely under an async lock."""

    def __init__(
        self,
        settings: Settings,
        db: SentinelDatabase,
        cg_client: Optional[CoinGeckoOnchainClient] = None,
        rpc_client: Optional[SolanaRpcClient] = None,
    ) -> None:
        self.settings = settings
        self.db = db
        self.cg_client = cg_client or CoinGeckoOnchainClient(settings)
        self.rpc_client = rpc_client or SolanaRpcClient(
            settings.solana_rpc_url, timeout_seconds=settings.http_timeout_seconds
        )
        self._scan_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None
        self._running = False

    @property
    def is_running(self) -> bool:
        return self._running and self._task is not None and not self._task.done()

    @property
    def scan_in_progress(self) -> bool:
        return self._scan_lock.locked()

    def start(self) -> None:
        """Start the autonomous background scanning loop."""
        if self.is_running:
            return
        self._stop_event.clear()
        self._running = True
        self._task = asyncio.create_task(self._loop(), name="sentinelsol-scanner-loop")
        logger.info(
            "Autonomous scanner started (interval=%ss, mode=%s)",
            self.settings.scan_interval_seconds,
            self.cg_client.effective_mode,
        )

    async def stop(self) -> None:
        """Gracefully stop the autonomous background loop."""
        self._running = False
        self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        logger.info("Autonomous scanner stopped")

    async def _loop(self) -> None:
        """Execute an initial scan immediately, then sleep SCAN_INTERVAL_SECONDS between cycles."""
        while not self._stop_event.is_set():
            try:
                await self.run_scan_cycle(trigger="autonomous")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # pragma: no cover - defensive loop guard
                logger.exception("Unhandled error in autonomous scan loop: %s", exc)

            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self.settings.scan_interval_seconds,
                )
            except asyncio.TimeoutError:
                continue

    async def _discover_pools(self) -> list[PoolSnapshot]:
        """Fetch trending_pools, new_pools, and megafilter in parallel and deduplicate."""
        trending_task = self.cg_client.fetch_trending_pools()
        new_task = self.cg_client.fetch_new_pools()
        megafilter_task = self.cg_client.fetch_megafilter_pools()

        trending, new_pools, megafilter = await asyncio.gather(
            trending_task, new_task, megafilter_task
        )

        merged: dict[str, PoolSnapshot] = {}
        for pool in [*trending, *new_pools, *megafilter]:
            existing = merged.get(pool.pool_address)
            if existing is None:
                merged[pool.pool_address] = pool
            else:
                for ep in pool.source_endpoints:
                    if ep not in existing.source_endpoints:
                        existing.source_endpoints.append(ep)
                if pool.reserve_usd > existing.reserve_usd:
                    existing.reserve_usd = pool.reserve_usd
                if pool.volume_24h_usd > existing.volume_24h_usd:
                    existing.volume_24h_usd = pool.volume_24h_usd

        return list(merged.values())

    async def _enrich_pool(
        self, pool: PoolSnapshot, semaphore: asyncio.Semaphore
    ) -> PoolSnapshot:
        """Fetch token info, last 30 trades, and live Solana RPC mint/freeze authorities."""
        async with semaphore:
            token_info, trades, authority_status = await asyncio.gather(
                self.cg_client.fetch_token_info(pool.base_token_address),
                self.cg_client.fetch_pool_trades(pool.pool_address, per_page=30),
                self.rpc_client.verify_mint_authorities(pool.base_token_address),
            )

        if token_info:
            pool.gt_score = (
                _safe_float(token_info.get("gt_score"), -1.0)
                if token_info.get("gt_score") is not None
                else None
            )
            if pool.gt_score is not None and pool.gt_score < 0:
                pool.gt_score = None
            holders = token_info.get("holders")
            if isinstance(holders, dict):
                if holders.get("count") is not None:
                    pool.holders_count = _safe_int(holders.get("count"))
                dist = holders.get("distribution_percentage")
                if isinstance(dist, dict) and dist.get("top_10") is not None:
                    pool.top_10_holders_pct = _safe_float(dist.get("top_10"))
            if token_info.get("mint_authority") is not None:
                pool.token_info_mint_authority = str(token_info.get("mint_authority"))
            if token_info.get("freeze_authority") is not None:
                pool.token_info_freeze_authority = str(token_info.get("freeze_authority"))

        if trades:
            pool.trade_summary = self.cg_client.summarize_trades(trades)

        pool.authority_status = authority_status
        return pool

    async def run_scan_cycle(self, trigger: str = "manual") -> ScanRunInfo:
        """Run one complete discovery -> enrichment -> analysis -> persistence cycle."""
        async with self._scan_lock:
            scan_id = self.db.record_scan_start(
                trigger=trigger, api_mode=self.cg_client.effective_mode
            )
            try:
                discovered = await self._discover_pools()
                ranked = sorted(discovered, key=_candidate_priority, reverse=True)
                to_enrich = ranked[: self.settings.max_enrich_pools]
                remainder = ranked[self.settings.max_enrich_pools :]

                semaphore = asyncio.Semaphore(3)
                enriched = list(
                    await asyncio.gather(
                        *(self._enrich_pool(pool, semaphore) for pool in to_enrich)
                    )
                )

                briefs: list[IntelligenceBrief] = []
                for pool in [*enriched, *remainder]:
                    briefs.extend(analyze_pool(pool))

                persisted = self.db.save_briefs(briefs)
                info = self.db.record_scan_finish(
                    scan_id=scan_id,
                    status="completed",
                    pools_discovered=len(discovered),
                    pools_enriched=len(enriched),
                    briefs_generated=len(briefs),
                    briefs_persisted=persisted,
                )
                logger.info(
                    "Scan #%s (%s) completed: discovered=%s enriched=%s briefs=%s persisted=%s",
                    scan_id,
                    trigger,
                    len(discovered),
                    len(enriched),
                    len(briefs),
                    persisted,
                )
                return info
            except Exception as exc:
                logger.exception("Scan #%s failed: %s", scan_id, exc)
                return self.db.record_scan_finish(
                    scan_id=scan_id,
                    status="error",
                    error_message=str(exc)[:300],
                )
