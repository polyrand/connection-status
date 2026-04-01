"""SQLite-backed metric store for decoupling collection from rendering."""

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

_SCHEMA = """\
CREATE TABLE IF NOT EXISTS "metric" (
  "id" INTEGER PRIMARY KEY,
  "ts" INTEGER NOT NULL AS (json_extract("data", '$.ts')) STORED,
  "metric_type" TEXT NOT NULL AS (json_extract("data", '$.metric_type')) STORED,
  "data" TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS "idx_metric_type_ts" ON "metric" ("metric_type", "ts");
"""


class MetricStore:
    """Write metrics from collectors, read them for rendering."""

    __slots__ = ("_db_path", "_conn")

    def __init__(self, *, db_path: Path) -> None:
        self._db_path = db_path
        self._conn = sqlite3.connect(
            str(db_path),
            isolation_level=None,
        )
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.executescript(_SCHEMA)

    def close(self) -> None:
        self._conn.close()

    # ── Writes ──────────────────────────────────────────────────────────

    def insert(self, *, metric_type: str, data: dict[str, Any]) -> None:
        """Insert a single metric row. Adds ts and metric_type to data."""
        blob = {
            "ts": int(time.time() * 1000),
            "metric_type": metric_type,
            **data,
        }
        self._conn.execute(
            'INSERT INTO "metric" ("data") VALUES (:data)',
            {"data": json.dumps(blob)},
        )

    # ── Reads ───────────────────────────────────────────────────────────

    def get_latest(self, *, metric_type: str) -> dict[str, Any] | None:
        """Return the most recent row for a metric type, or None."""
        row = self._conn.execute(
            'SELECT "data" FROM "metric"'
            ' WHERE "metric_type" = :mt'
            ' ORDER BY "ts" DESC LIMIT 1',
            {"mt": metric_type},
        ).fetchone()
        if row is None:
            return None
        result: dict[str, Any] = json.loads(row[0])
        return result

    def get_recent(self, *, metric_type: str, limit: int) -> list[dict[str, Any]]:
        """Return last N rows for a metric type in chronological order."""
        rows = self._conn.execute(
            'SELECT "data" FROM "metric"'
            ' WHERE "metric_type" = :mt'
            ' ORDER BY "ts" DESC LIMIT :limit',
            {"mt": metric_type, "limit": limit},
        ).fetchall()
        result: list[dict[str, Any]] = [json.loads(r[0]) for r in reversed(rows)]
        return result

    def get_latest_per_key(self, *, metric_type: str, key: str) -> list[dict[str, Any]]:
        """Return the latest row per unique value of a JSON key.

        Used for providers (key="provider") and interfaces (key="name").
        The key parameter is always a hardcoded string from our code.
        """
        # json_extract path must be built via string formatting since
        # sqlite3 params can't go into json paths. Safe because key
        # comes from our code, never user input.
        query = (
            'SELECT "data" FROM "metric"'
            ' WHERE "metric_type" = :mt AND "id" IN ('
            '   SELECT MAX("id") FROM "metric"'
            '   WHERE "metric_type" = :mt'
            f"   GROUP BY json_extract(\"data\", '$.{key}')"
            " )"
            ' ORDER BY "ts" DESC'
        )
        rows = self._conn.execute(query, {"mt": metric_type}).fetchall()
        result: list[dict[str, Any]] = [json.loads(r[0]) for r in rows]
        return result

    # ── Computed metrics ────────────────────────────────────────────────

    def compute_jitter(self, *, window: int = 10) -> float | None:
        """Avg absolute diff of consecutive router_ping latency values."""
        rows = self.get_recent(metric_type="router_ping", limit=window)
        latencies: list[float] = [
            float(r["latency_ms"]) for r in rows if r.get("latency_ms") is not None
        ]
        if len(latencies) < 2:
            return 0.0 if len(latencies) == 1 else None
        diffs = [abs(latencies[i] - latencies[i - 1]) for i in range(1, len(latencies))]
        return sum(diffs) / len(diffs)

    def compute_loss(self, *, window: int = 20) -> float:
        """Percentage of router_ping rows where latency_ms is null."""
        rows = self.get_recent(metric_type="router_ping", limit=window)
        if not rows:
            return 0.0
        failures = sum(1 for r in rows if r.get("latency_ms") is None)
        return (failures / len(rows)) * 100

    def compute_interface_rates(self) -> dict[str, tuple[float, float]]:
        """Compute download/upload rates per interface from last 2 samples.

        Returns dict mapping interface name to (down_bytes_per_sec, up_bytes_per_sec).
        """
        # Get the latest 2 rows per interface
        rows = self._conn.execute(
            'SELECT "data" FROM "metric"'
            ' WHERE "metric_type" = :mt'
            ' ORDER BY "ts" DESC'
            " LIMIT 200",
            {"mt": "interface_stats"},
        ).fetchall()

        # Group by interface name, keep last 2
        per_iface: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            d: dict[str, Any] = json.loads(row[0])
            name = str(d["name"])
            if name not in per_iface:
                per_iface[name] = []
            if len(per_iface[name]) < 2:
                per_iface[name].append(d)

        rates: dict[str, tuple[float, float]] = {}
        for name, samples in per_iface.items():
            if len(samples) < 2:
                rates[name] = (0.0, 0.0)
                continue
            # samples[0] is newer (DESC order), samples[1] is older
            newer = samples[0]
            older = samples[1]
            elapsed_ms = int(newer["ts"]) - int(older["ts"])
            if elapsed_ms <= 0:
                rates[name] = (0.0, 0.0)
                continue
            elapsed_s = elapsed_ms / 1000.0
            down_rate = (
                int(newer["bytes_recv"]) - int(older["bytes_recv"])
            ) / elapsed_s
            up_rate = (int(newer["bytes_sent"]) - int(older["bytes_sent"])) / elapsed_s
            rates[name] = (max(0.0, down_rate), max(0.0, up_rate))

        return rates

    def get_speed_test_history(self, *, limit: int = 10) -> list[dict[str, Any]]:
        """Return recent speed test results."""
        return self.get_recent(metric_type="speed_test", limit=limit)

    # ── Maintenance ─────────────────────────────────────────────────────

    def prune(self, *, max_age_ms: int) -> None:
        """Delete rows older than max_age_ms."""
        cutoff = int(time.time() * 1000) - max_age_ms
        self._conn.execute(
            'DELETE FROM "metric" WHERE "ts" < :cutoff',
            {"cutoff": cutoff},
        )
