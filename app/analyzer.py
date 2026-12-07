"""Grounded anomaly and signal classification engine for SentinelSol.

Every generated IntelligenceBrief is strictly grounded in fetched telemetry:
zero fabricated metrics, and every summary explicitly cites exact pool_address,
reserve_usd, volume_24h_usd, age_hours, and timestamp.
"""

from __future__ import annotations

import hashlib
from datetime import timezone
from typing import Optional

from app.models import (
    AuthorityStatus,
    GroundedEvidence,
    IntelligenceBrief,
    PoolSnapshot,
    SeverityLevel,
    SignalType,
)

# Grounded heuristic thresholds (documented and deterministic)
YOUNG_POOL_MAX_AGE_HOURS = 72.0
MATURE_POOL_MIN_AGE_HOURS = 72.0
WASH_VOLUME_RATIO_THRESHOLD = 5.0
WASH_MIN_VOLUME_USD = 10_000.0
THIN_LIQUIDITY_MAX_RESERVE_USD = 25_000.0
THIN_LIQUIDITY_MIN_CHANGE_PCT = 50.0
VERIFIED_MOMENTUM_MIN_RESERVE_USD = 50_000.0
VERIFIED_MOMENTUM_MIN_VOLUME_USD = 25_000.0

HIGH_RISK_TOKEN2022_EXTENSIONS = {"permanentDelegate", "mintCloseAuthority"}


def _build_fingerprint(snapshot: PoolSnapshot, signal_type: SignalType) -> str:
    """Create a deterministic deduplication fingerprint per pool, signal, and hour window."""
    ts = snapshot.fetched_at.astimezone(timezone.utc)
    hour_bucket = ts.strftime("%Y-%m-%dT%H")
    reserve_bucket = int(snapshot.reserve_usd // 1000)
    volume_bucket = int(snapshot.volume_24h_usd // 5000)
    raw = (
        f"{snapshot.pool_address}|{signal_type.value}|"
        f"{hour_bucket}|{reserve_bucket}|{volume_bucket}"
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _is_info_authority_active(raw_value: Optional[str]) -> bool:
    if not raw_value:
        return False
    normalized = raw_value.strip().lower()
    return normalized not in {"", "no", "none", "null", "disabled", "renounced", "false"}


def _build_evidence(snapshot: PoolSnapshot, timestamp_iso: str) -> GroundedEvidence:
    ratio = (
        round(snapshot.volume_24h_usd / snapshot.reserve_usd, 2)
        if snapshot.reserve_usd > 0
        else (round(snapshot.volume_24h_usd, 2) if snapshot.volume_24h_usd > 0 else 0.0)
    )
    auth = snapshot.authority_status
    trades = snapshot.trade_summary

    return GroundedEvidence(
        pool_address=snapshot.pool_address,
        token_address=snapshot.base_token_address,
        reserve_usd=snapshot.reserve_usd,
        volume_24h_usd=snapshot.volume_24h_usd,
        volume_to_reserve_ratio=ratio,
        price_change_24h_pct=snapshot.price_change_24h_pct,
        age_hours=snapshot.age_hours,
        timestamp=timestamp_iso,
        tx_count_24h=snapshot.tx_count_24h,
        sampled_trades_count=trades.sampled_trades_count if trades else 0,
        anomalous_trades_count=trades.anomalous_trades_count if trades else 0,
        unique_traders_count=trades.unique_traders_count if trades else 0,
        mint_authority=auth.mint_authority if auth else snapshot.token_info_mint_authority,
        freeze_authority=auth.freeze_authority if auth else snapshot.token_info_freeze_authority,
        is_mint_active=auth.is_mint_active if auth else None,
        is_freeze_active=auth.is_freeze_active if auth else None,
        token_program=auth.token_program if auth else None,
        supply_ui_amount=auth.supply_ui_amount if auth else None,
        verified_via_rpc=auth.verified_via_rpc if auth else False,
        top_10_holders_pct=snapshot.top_10_holders_pct,
        gt_score=snapshot.gt_score,
        source_endpoints=list(snapshot.source_endpoints),
    )


def _citation_tail(snapshot: PoolSnapshot, timestamp_iso: str) -> str:
    return (
        f"pool_address={snapshot.pool_address}, "
        f"reserve_usd=${snapshot.reserve_usd:.2f}, "
        f"volume_24h_usd=${snapshot.volume_24h_usd:.2f}, "
        f"age_hours={snapshot.age_hours:.2f}h, "
        f"timestamp={timestamp_iso}"
    )


def _make_brief(
    snapshot: PoolSnapshot,
    signal_type: SignalType,
    severity: SeverityLevel,
    summary: str,
    evidence: GroundedEvidence,
    timestamp_iso: str,
) -> IntelligenceBrief:
    return IntelligenceBrief(
        fingerprint=_build_fingerprint(snapshot, signal_type),
        pool_address=snapshot.pool_address,
        token_address=snapshot.base_token_address,
        token_symbol=snapshot.base_token_symbol,
        token_name=snapshot.base_token_name,
        pool_name=snapshot.pool_name,
        dex_id=snapshot.dex_id,
        signal_type=signal_type,
        severity=severity,
        summary=summary,
        reserve_usd=snapshot.reserve_usd,
        volume_24h_usd=snapshot.volume_24h_usd,
        age_hours=snapshot.age_hours,
        timestamp=timestamp_iso,
        evidence=evidence,
        created_at=timestamp_iso,
    )


def analyze_pool(snapshot: PoolSnapshot) -> list[IntelligenceBrief]:
    """Classify a PoolSnapshot into zero or more grounded IntelligenceBrief findings."""
    timestamp_iso = snapshot.fetched_at.astimezone(timezone.utc).isoformat()
    evidence = _build_evidence(snapshot, timestamp_iso)
    citation = _citation_tail(snapshot, timestamp_iso)
    briefs: list[IntelligenceBrief] = []

    # 1. WASH_VOLUME_RISK: volume >> reserve on young pool
    is_young = snapshot.age_hours <= YOUNG_POOL_MAX_AGE_HOURS
    high_turnover = (
        snapshot.reserve_usd > 0
        and (snapshot.volume_24h_usd / snapshot.reserve_usd) >= WASH_VOLUME_RATIO_THRESHOLD
        and snapshot.volume_24h_usd >= WASH_MIN_VOLUME_USD
    ) or (snapshot.reserve_usd == 0 and snapshot.volume_24h_usd >= WASH_MIN_VOLUME_USD)

    if is_young and high_turnover:
        ratio_text = (
            f"{evidence.volume_to_reserve_ratio:.2f}x"
            if snapshot.reserve_usd > 0
            else "infinite (zero reserve)"
        )
        trade_note = ""
        if snapshot.trade_summary and snapshot.trade_summary.sampled_trades_count > 0:
            tsum = snapshot.trade_summary
            trade_note = (
                f" Sampled {tsum.sampled_trades_count} recent trades across "
                f"{tsum.unique_traders_count} unique wallets "
                f"({tsum.anomalous_trades_count} flagged anomalous)."
            )
        severity: SeverityLevel = (
            "critical" if evidence.volume_to_reserve_ratio >= 15.0 else "high"
        )
        summary = (
            f"[{snapshot.base_token_symbol}/{snapshot.quote_token_symbol} on {snapshot.dex_id}] "
            f"Young pool exhibits 24h volume {ratio_text} its reserve.{trade_note} "
            f"Grounded metrics: {citation}."
        )
        briefs.append(
            _make_brief(
                snapshot,
                SignalType.WASH_VOLUME_RISK,
                severity,
                summary,
                evidence,
                timestamp_iso,
            )
        )

    # 2. THIN_LIQUIDITY_TRAP: reserve < $25k with high 24h price change
    if (
        snapshot.reserve_usd < THIN_LIQUIDITY_MAX_RESERVE_USD
        and abs(snapshot.price_change_24h_pct) >= THIN_LIQUIDITY_MIN_CHANGE_PCT
    ):
        severity = "high" if snapshot.reserve_usd < 10_000.0 else "medium"
        summary = (
            f"[{snapshot.base_token_symbol}/{snapshot.quote_token_symbol} on {snapshot.dex_id}] "
            f"Thin liquidity pool (<$25,000 reserve) recorded a "
            f"{snapshot.price_change_24h_pct:+.2f}% 24h price swing across "
            f"{snapshot.tx_count_24h} transactions. Grounded metrics: {citation}."
        )
        briefs.append(
            _make_brief(
                snapshot,
                SignalType.THIN_LIQUIDITY_TRAP,
                severity,
                summary,
                evidence,
                timestamp_iso,
            )
        )

    # 3. CONTROL_RISK: active mint and/or freeze authority (or dangerous Token-2022 extensions)
    auth: Optional[AuthorityStatus] = snapshot.authority_status
    active_reasons: list[str] = []
    if auth and auth.verified_via_rpc:
        if auth.is_mint_active and auth.mint_authority:
            active_reasons.append(f"active mintAuthority={auth.mint_authority}")
        if auth.is_freeze_active and auth.freeze_authority:
            active_reasons.append(f"active freezeAuthority={auth.freeze_authority}")
        risky_exts = [ext for ext in auth.extensions if ext in HIGH_RISK_TOKEN2022_EXTENSIONS]
        if risky_exts:
            active_reasons.append(f"Token-2022 extensions={','.join(risky_exts)}")
        verification_label = "Solana RPC getAccountInfo"
    else:
        if _is_info_authority_active(snapshot.token_info_mint_authority):
            active_reasons.append(
                f"token_info mint_authority={snapshot.token_info_mint_authority}"
            )
        if _is_info_authority_active(snapshot.token_info_freeze_authority):
            active_reasons.append(
                f"token_info freeze_authority={snapshot.token_info_freeze_authority}"
            )
        verification_label = "CoinGecko token_info"

    if active_reasons:
        supply_note = (
            f" Reported token supply={auth.supply_ui_amount}."
            if auth and auth.supply_ui_amount
            else ""
        )
        severity = "critical" if (auth and auth.is_mint_active and auth.is_freeze_active) else "high"
        summary = (
            f"[{snapshot.base_token_symbol}/{snapshot.quote_token_symbol} on {snapshot.dex_id}] "
            f"Centralized token control detected via {verification_label}: "
            f"{'; '.join(active_reasons)}.{supply_note} Grounded metrics: {citation}."
        )
        briefs.append(
            _make_brief(
                snapshot,
                SignalType.CONTROL_RISK,
                severity,
                summary,
                evidence,
                timestamp_iso,
            )
        )

    # 4. VERIFIED_MOMENTUM: mature pool, deep liquidity, RPC-verified disabled authorities
    authorities_disabled = (
        auth is not None
        and auth.verified_via_rpc
        and not auth.is_mint_active
        and not auth.is_freeze_active
        and not any(ext in HIGH_RISK_TOKEN2022_EXTENSIONS for ext in auth.extensions)
    )
    if (
        not briefs
        and authorities_disabled
        and snapshot.age_hours >= MATURE_POOL_MIN_AGE_HOURS
        and snapshot.reserve_usd >= VERIFIED_MOMENTUM_MIN_RESERVE_USD
        and snapshot.volume_24h_usd >= VERIFIED_MOMENTUM_MIN_VOLUME_USD
    ):
        supply_note = (
            f" Verified supply={auth.supply_ui_amount}."
            if auth and auth.supply_ui_amount
            else ""
        )
        summary = (
            f"[{snapshot.base_token_symbol}/{snapshot.quote_token_symbol} on {snapshot.dex_id}] "
            f"Mature pool with deep liquidity, disabled mint & freeze authorities (verified via Solana RPC), "
            f"and {snapshot.price_change_24h_pct:+.2f}% 24h change.{supply_note} "
            f"Grounded metrics: {citation}."
        )
        briefs.append(
            _make_brief(
                snapshot,
                SignalType.VERIFIED_MOMENTUM,
                "low",
                summary,
                evidence,
                timestamp_iso,
            )
        )

    return briefs


def analyze_pools(snapshots: list[PoolSnapshot]) -> list[IntelligenceBrief]:
    """Analyze a batch of PoolSnapshots and return all grounded briefs."""
    results: list[IntelligenceBrief] = []
    for snapshot in snapshots:
        results.extend(analyze_pool(snapshot))
    return results
