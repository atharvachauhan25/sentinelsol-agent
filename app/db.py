"""SQLite persistence layer for SentinelSol intelligence briefs and scan telemetry."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from app.models import GroundedEvidence, IntelligenceBrief, ScanRunInfo, SignalType


class SentinelDatabase:
    """Thread-safe SQLite store with brief deduplication."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS briefs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    fingerprint TEXT NOT NULL UNIQUE,
                    pool_address TEXT NOT NULL,
                    token_address TEXT NOT NULL,
                    token_symbol TEXT NOT NULL,
                    token_name TEXT NOT NULL,
                    pool_name TEXT NOT NULL,
                    dex_id TEXT NOT NULL,
                    signal_type TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    reserve_usd REAL NOT NULL,
                    volume_24h_usd REAL NOT NULL,
                    age_hours REAL NOT NULL,
                    timestamp TEXT NOT NULL,
                    evidence_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_briefs_created_at
                    ON briefs(created_at DESC, id DESC);
                CREATE INDEX IF NOT EXISTS idx_briefs_signal_type
                    ON briefs(signal_type);
                CREATE INDEX IF NOT EXISTS idx_briefs_pool_signal
                    ON briefs(pool_address, signal_type);

                CREATE TABLE IF NOT EXISTS scan_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    trigger TEXT NOT NULL,
                    status TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    pools_discovered INTEGER NOT NULL DEFAULT 0,
                    pools_enriched INTEGER NOT NULL DEFAULT 0,
                    briefs_generated INTEGER NOT NULL DEFAULT 0,
                    briefs_persisted INTEGER NOT NULL DEFAULT 0,
                    api_mode TEXT NOT NULL,
                    error_message TEXT
                );
                """
            )

    def save_briefs(self, briefs: list[IntelligenceBrief]) -> int:
        """Persist briefs with deduplication via unique fingerprint.

        Returns the number of newly inserted rows.
        """
        if not briefs:
            return 0
        inserted = 0
        with self._connect() as conn:
            for brief in briefs:
                cursor = conn.execute(
                    """
                    INSERT OR IGNORE INTO briefs (
                        fingerprint, pool_address, token_address, token_symbol,
                        token_name, pool_name, dex_id, signal_type, severity,
                        summary, reserve_usd, volume_24h_usd, age_hours,
                        timestamp, evidence_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        brief.fingerprint,
                        brief.pool_address,
                        brief.token_address,
                        brief.token_symbol,
                        brief.token_name,
                        brief.pool_name,
                        brief.dex_id,
                        brief.signal_type.value,
                        brief.severity,
                        brief.summary,
                        brief.reserve_usd,
                        brief.volume_24h_usd,
                        brief.age_hours,
                        brief.timestamp,
                        brief.evidence.model_dump_json(),
                        brief.created_at,
                    ),
                )
                if cursor.rowcount > 0:
                    inserted += 1
        return inserted

    def get_briefs(
        self,
        signal_type: Optional[SignalType] = None,
        search: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[IntelligenceBrief], int]:
        """Fetch persisted intelligence briefs ordered newest-first."""
        clauses: list[str] = []
        params: list[object] = []

        if signal_type is not None:
            clauses.append("signal_type = ?")
            params.append(signal_type.value)

        if search:
            like = f"%{search.strip()}%"
            clauses.append(
                "(pool_address LIKE ? OR token_address LIKE ? OR token_symbol LIKE ? OR token_name LIKE ?)"
            )
            params.extend([like, like, like, like])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        with self._connect() as conn:
            total_row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM briefs {where_sql}", params
            ).fetchone()
            total = int(total_row["cnt"]) if total_row else 0

            rows = conn.execute(
                f"""
                SELECT * FROM briefs
                {where_sql}
                ORDER BY created_at DESC, id DESC
                LIMIT ? OFFSET ?
                """,
                [*params, limit, offset],
            ).fetchall()

        items = [self._row_to_brief(row) for row in rows]
        return items, total

    def get_counts_by_signal(self) -> dict[str, int]:
        """Return counts grouped by SignalType."""
        counts = {signal.value: 0 for signal in SignalType}
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT signal_type, COUNT(*) AS cnt FROM briefs GROUP BY signal_type"
            ).fetchall()
        for row in rows:
            counts[row["signal_type"]] = int(row["cnt"])
        return counts

    def get_total_briefs(self) -> int:
        """Return total persisted brief count."""
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM briefs").fetchone()
        return int(row["cnt"]) if row else 0

    def record_scan_start(self, trigger: str, api_mode: str) -> int:
        """Insert a running scan_runs row and return its ID."""
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO scan_runs (trigger, status, started_at, api_mode)
                VALUES (?, 'running', ?, ?)
                """,
                (trigger, now, api_mode),
            )
            return int(cursor.lastrowid)

    def record_scan_finish(
        self,
        scan_id: int,
        status: str,
        pools_discovered: int = 0,
        pools_enriched: int = 0,
        briefs_generated: int = 0,
        briefs_persisted: int = 0,
        error_message: Optional[str] = None,
    ) -> ScanRunInfo:
        """Update a scan_runs row on completion or failure."""
        finished_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE scan_runs
                SET status = ?, finished_at = ?, pools_discovered = ?,
                    pools_enriched = ?, briefs_generated = ?,
                    briefs_persisted = ?, error_message = ?
                WHERE id = ?
                """,
                (
                    status,
                    finished_at,
                    pools_discovered,
                    pools_enriched,
                    briefs_generated,
                    briefs_persisted,
                    error_message,
                    scan_id,
                ),
            )
            row = conn.execute("SELECT * FROM scan_runs WHERE id = ?", (scan_id,)).fetchone()
        assert row is not None
        return self._row_to_scan_run(row)

    def get_last_scan(self) -> Optional[ScanRunInfo]:
        """Return the most recent scan run record, if any."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM scan_runs ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return self._row_to_scan_run(row) if row else None

    @staticmethod
    def _row_to_brief(row: sqlite3.Row) -> IntelligenceBrief:
        evidence_data = json.loads(row["evidence_json"])
        return IntelligenceBrief(
            id=int(row["id"]),
            fingerprint=row["fingerprint"],
            pool_address=row["pool_address"],
            token_address=row["token_address"],
            token_symbol=row["token_symbol"],
            token_name=row["token_name"],
            pool_name=row["pool_name"],
            dex_id=row["dex_id"],
            signal_type=SignalType(row["signal_type"]),
            severity=row["severity"],
            summary=row["summary"],
            reserve_usd=float(row["reserve_usd"]),
            volume_24h_usd=float(row["volume_24h_usd"]),
            age_hours=float(row["age_hours"]),
            timestamp=row["timestamp"],
            evidence=GroundedEvidence.model_validate(evidence_data),
            created_at=row["created_at"],
        )

    @staticmethod
    def _row_to_scan_run(row: sqlite3.Row) -> ScanRunInfo:
        return ScanRunInfo(
            id=int(row["id"]),
            trigger=row["trigger"],
            status=row["status"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            pools_discovered=int(row["pools_discovered"]),
            pools_enriched=int(row["pools_enriched"]),
            briefs_generated=int(row["briefs_generated"]),
            briefs_persisted=int(row["briefs_persisted"]),
            api_mode=row["api_mode"],
            error_message=row["error_message"],
        )
