"""Append-only archive of observed public catalog prices.

Niche reagents (bacteriostatic water, research-grade compounds) have no public
historical price series, so the first query can only return a point quote. This
module keeps every catalog quote the supplier survey observes, which turns
repeated queries into a real time series: once one comparable product/pack has
enough observation days, the survey runs the same rolling-backtest forecaster
used for commodities and returns an interval instead of a refund.

Storage is a local SQLite file. Nothing here fetches data or talks to a model;
callers hand in quotes that were already parsed from public catalog pages.
"""

from __future__ import annotations

import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
from typing import Any, Sequence

from resource_registry import forecasting

DEFAULT_DB_PATH = Path(__file__).with_name("price_archive.db")
# forecast_series rejects horizons it cannot backtest: 24 training points plus
# the horizon plus at least 8 rolling windows are required (35 for horizon 3).
MIN_FORECAST_OBSERVATIONS = 35

_PACK_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(mg|g|kg)\b", re.IGNORECASE)
_PACK_FACTOR_MG = {"mg": 1.0, "g": 1000.0, "kg": 1_000_000.0}

_SCHEMA = """
CREATE TABLE IF NOT EXISTS price_observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_key TEXT NOT NULL,
    product_query TEXT NOT NULL,
    vendor TEXT,
    region TEXT,
    grade TEXT,
    pack_size TEXT,
    pack_mg REAL,
    price REAL NOT NULL,
    currency TEXT,
    source_url TEXT,
    observed_at TEXT NOT NULL,
    observed_day TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_price_obs_unique
    ON price_observations(
        product_key, vendor, region, pack_size, currency, price, observed_day
    );
"""


def db_path() -> Path:
    """Resolve the archive DB at call time so tests can point it elsewhere."""
    return Path(os.getenv("GLOBALBRAIN_PRICE_ARCHIVE_DB", str(DEFAULT_DB_PATH)))


def product_key(query: str) -> str:
    """Normalise a product query into a stable archive key."""
    text = re.sub(r"\s+", " ", (query or "").strip().casefold())
    return text[:200]


def normalize_pack(pack_size: str | None) -> str | None:
    """Normalise whitespace/case so "1mg", "1 mg" and "1  MG" share one group."""
    if not isinstance(pack_size, str):
        return None
    text = re.sub(r"\s+", " ", pack_size.strip())
    text = re.sub(r"(\d)\s*(mg|g|kg)\b", r"\1 \2", text, flags=re.IGNORECASE)
    return text or None


def pack_mg(pack_size: str | None) -> float | None:
    """Convert "10 mg" / "1 g" / "1 kg" into a milligram quantity."""
    if not isinstance(pack_size, str):
        return None
    match = _PACK_RE.search(pack_size)
    if not match:
        return None
    quantity = float(match.group(1))
    if quantity <= 0:
        return None
    return quantity * _PACK_FACTOR_MG[match.group(2).casefold()]


def _connect() -> sqlite3.Connection:
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


@contextmanager
def _open():
    """Connection scope that always closes the handle (SQLite's own context
    manager only commits; Windows keeps temp files locked until close)."""
    conn = _connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def record_quotes(
    product_query: str,
    quotes: Sequence[dict[str, Any]] | None,
    observed_at: datetime | None = None,
) -> int:
    """Persist parsed catalog quotes; identical quotes on one day are deduplicated."""
    timestamp = observed_at or datetime.now(timezone.utc)
    day = timestamp.date().isoformat()
    inserted = 0
    with _open() as conn:
        conn.executescript(_SCHEMA)
        for quote in quotes or []:
            price = quote.get("price")
            if (
                isinstance(price, bool)
                or not isinstance(price, (int, float))
                or not price > 0
            ):
                continue
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO price_observations (
                    product_key, product_query, vendor, region, grade,
                    pack_size, pack_mg, price, currency, source_url,
                    observed_at, observed_day
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    product_key(product_query),
                    str(product_query)[:200],
                    quote.get("vendor"),
                    quote.get("region"),
                    quote.get("grade"),
                    normalize_pack(quote.get("pack_size")),
                    pack_mg(quote.get("pack_size")),
                    float(price),
                    quote.get("currency"),
                    quote.get("source_url"),
                    timestamp.isoformat(),
                    day,
                ),
            )
            inserted += cursor.rowcount
        conn.commit()
    return inserted


def quote_range(quotes: Sequence[dict[str, Any]] | None) -> dict[str, Any]:
    """Price spread of current quotes, normalised per milligram when possible.

    This describes a cross-source snapshot, not a forecast: the same product in
    different pack sizes and vendors is compared per milligram within one
    currency, and the raw pack prices are kept for verification.
    """
    groups: dict[str, list[dict[str, Any]]] = {}
    for quote in quotes or []:
        currency = str(quote.get("currency") or "unknown")
        groups.setdefault(currency, []).append(quote)

    summary: dict[str, Any] = {}
    comparable: dict[str, list[dict[str, Any]]] = {}
    for currency, items in groups.items():
        per_mg = []
        pack_prices = []
        for item in items:
            price = item.get("price")
            if isinstance(price, bool) or not isinstance(price, (int, float)):
                continue
            pack_size = normalize_pack(item.get("pack_size")) or str(item.get("pack_size"))
            pack_prices.append(f"{pack_size}: {price}")
            quantity = pack_mg(item.get("pack_size"))
            if quantity and price > 0:
                per_mg.append(price / quantity)
                comparable.setdefault(f"{pack_size}|{currency}", []).append(
                    {
                        "vendor": item.get("vendor"),
                        "region": item.get("region"),
                        "per_mg": round(price / quantity, 6),
                    }
                )
        summary[currency] = {
            "quote_count": len(items),
            "pack_prices": pack_prices,
            "per_mg_min": round(min(per_mg), 6) if per_mg else None,
            "per_mg_median": round(median(per_mg), 6) if per_mg else None,
            "per_mg_max": round(max(per_mg), 6) if per_mg else None,
        }
        # Same pack + same currency across vendors/regions: the comparable spread
        # rather than the pack-size ladder.
        summary[currency]["by_pack"] = []
        for key, entries in sorted(comparable.items()):
            pack_size, pack_currency = key.split("|", 1)
            if pack_currency != currency:
                continue
            values = [entry["per_mg"] for entry in entries]
            summary[currency]["by_pack"].append(
                {
                    "pack_size": pack_size,
                    "vendor_count": len({entry["vendor"] for entry in entries if entry["vendor"]}),
                    "per_mg_min": min(values),
                    "per_mg_max": max(values),
                    "spread_ratio": round(max(values) / min(values), 2) if min(values) > 0 else None,
                }
            )
    return summary


def latest_source_url(product_query: str) -> str | None:
    """Most recent non-empty source URL recorded for a product query."""
    key = product_key(product_query)
    with _open() as conn:
        conn.executescript(_SCHEMA)
        row = conn.execute(
            "SELECT source_url FROM price_observations "
            "WHERE product_key = ? AND source_url IS NOT NULL AND source_url != '' "
            "ORDER BY observed_at DESC, id DESC LIMIT 1",
            (key,),
        ).fetchone()
    return row["source_url"] if row else None


def _row_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "vendor": row["vendor"],
        "region": row["region"],
        "grade": row["grade"],
        "pack_size": row["pack_size"],
        "price": row["price"],
        "currency": row["currency"],
        "source_url": row["source_url"],
        "observed_at": row["observed_at"],
    }


def series(product_query: str, horizon: int = 3) -> dict[str, Any]:
    """Return archived observations and, when possible, a backtested forecast.

    Observations are grouped by (vendor, region, pack_size, currency) so only
    comparable quotes feed the forecast. The group with the most distinct
    observation days is used; the forecast runs on one median price per day.
    """
    key = product_key(product_query)
    with _open() as conn:
        conn.executescript(_SCHEMA)
        rows = conn.execute(
            "SELECT * FROM price_observations WHERE product_key = ? ORDER BY observed_at",
            (key,),
        ).fetchall()

    if not rows:
        return {
            "product_key": key,
            "observation_count": 0,
            "observation_days": 0,
            "first_observed": None,
            "last_observed": None,
            "forecast_status": "no_history",
            "message": (
                "尚无历史观测。本次报价已归档；对同一产品的后续查询会逐步累积时间序列，"
                "达到所需观测天数后可自动给出带区间的回测预测。"
            ),
        }

    days = sorted({row["observed_day"] for row in rows})
    groups: dict[tuple, list[sqlite3.Row]] = {}
    for row in rows:
        groups.setdefault(
            (row["vendor"], row["region"], row["pack_size"], row["currency"]),
            [],
        ).append(row)
    best_group = max(
        groups.values(), key=lambda items: len({item["observed_day"] for item in items})
    )
    group_days = sorted({item["observed_day"] for item in best_group})
    latest = rows[-1]

    payload: dict[str, Any] = {
        "product_key": key,
        "observation_count": len(rows),
        "observation_days": len(days),
        "first_observed": rows[0]["observed_at"],
        "last_observed": latest["observed_at"],
        "latest_quote": _row_dict(latest),
        "series_group": {
            "vendor": best_group[0]["vendor"],
            "region": best_group[0]["region"],
            "pack_size": best_group[0]["pack_size"],
            "currency": best_group[0]["currency"],
        },
        "series_days_in_group": len(group_days),
    }

    if len(group_days) < MIN_FORECAST_OBSERVATIONS:
        payload["forecast_status"] = "insufficient_history"
        payload["required_observation_days"] = MIN_FORECAST_OBSERVATIONS
        payload["message"] = (
            "尚无足以上做滚动回测的历史序列，未生成统计预测。"
            "请用 current_quote_range 作为当前报价区间并说明无法给出趋势方向；"
            "本次观测已归档，后续查询会累积序列。"
        )
        return payload

    by_day: dict[str, list[float]] = {}
    for item in best_group:
        by_day.setdefault(item["observed_day"], []).append(float(item["price"]))
    day_keys = sorted(by_day)
    values = [median(by_day[day]) for day in day_keys]
    forecast = forecasting.forecast_series(
        values,
        horizon,
        dates=day_keys,
        min_history=24,
        periods_per_year=None,
    )
    payload["forecast_status"] = forecast.get("status")
    payload["forecast"] = forecast
    return payload
