"""Persist structured public-data gaps discovered during price/source surveys.

A zero-quote supplier survey is a first-class finding, not a silent success:
the gap records what was asked, which public sources were tried, and why no
usable data came back, so later runs can trigger discovery or explain limits.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from resource_registry.db import connect

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS data_gaps (
    gap_id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_query TEXT NOT NULL,
    reason TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    tried_sources TEXT NOT NULL DEFAULT '[]',
    queries TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);
"""


def initialize() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA_SQL)


def record_gap(
    product_query: str,
    reason: str,
    detail: str = "",
    tried_sources: list[str] | None = None,
    queries: list[str] | None = None,
) -> int:
    """Insert one gap record and return its gap_id."""
    initialize()
    now = datetime.now(timezone.utc).isoformat()
    with connect() as conn:
        cursor = conn.execute(
            """INSERT INTO data_gaps(product_query, reason, detail, tried_sources, queries, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (
                str(product_query)[:200],
                str(reason)[:80],
                str(detail)[:500],
                json.dumps(tried_sources or [], ensure_ascii=False),
                json.dumps(queries or [], ensure_ascii=False),
                now,
            ),
        )
        return int(cursor.lastrowid)


def recent_gaps(limit: int = 50) -> list[dict[str, Any]]:
    initialize()
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM data_gaps ORDER BY gap_id DESC LIMIT ?", (int(limit),)
        ).fetchall()
    return [dict(row) for row in rows]


def summary() -> dict[str, Any]:
    initialize()
    with connect() as conn:
        total = conn.execute("SELECT COUNT(*) FROM data_gaps").fetchone()[0]
        by_reason = [
            {"reason": row["reason"], "count": row["count"]}
            for row in conn.execute(
                "SELECT reason, COUNT(*) AS count FROM data_gaps GROUP BY reason ORDER BY count DESC"
            ).fetchall()
        ]
    return {"total": total, "by_reason": by_reason}
