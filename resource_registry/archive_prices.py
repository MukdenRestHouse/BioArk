"""Backfill historical public catalog prices from Internet Archive snapshots.

Suppliers publish only the current catalog price; earlier prices live in
commercial databases. The Internet Archive has crawled some supplier product
pages for years, so archived snapshots of those public pages are a legitimate
(if sparse) source of historical catalog quotes. This module parses archived
snapshots into the same quote shape used by the live supplier survey and
records them in ``price_archive`` with the snapshot date as observation day.

Nothing here bypasses access controls: only public Wayback Machine pages for
allow-listed supplier hosts are read, one snapshot at a time with a delay.
"""

from __future__ import annotations

import asyncio
import html
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

import httpx

WAYBACK_CDX_URL = "https://web.archive.org/cdx/search/cdx"
WAYBACK_WEB_URL = "https://web.archive.org/web"
MAX_ARCHIVE_PAGE_BYTES = 4 * 1024 * 1024
MAX_CDX_ROWS = 300
USER_AGENT = "BioArk-Research/1.0 (public catalog price lookup)"

# Allow-listed supplier hosts; each maps to the vendor name and the region label
# used by the live supplier survey for each currency.
SUPPLIER_HOSTS: dict[str, dict[str, Any]] = {
    "www.medchemexpress.com": {
        "vendor": "MedChemExpress",
        "regions": {"USD": "美国/全球官网", "CNY": "中国区目录价"},
    },
    "www.targetmol.com": {
        "vendor": "TargetMol",
        "regions": {"USD": "美国/全球官网", "CNY": "中国区目录价"},
    },
    "www.targetmol.cn": {
        "vendor": "TargetMol",
        "regions": {"CNY": "中国官网", "USD": "美国/全球官网"},
    },
}

# Current MedChemExpress pages embed the quote table as JSON (often HTML-escaped
# as &quot; in the page source).
_JSON_ROW_RE = re.compile(
    r'"originalSize"\s*:\s*"(?P<size>[^"]+)"'
    r'(?P<mid>(?:(?!originalSize).){0,260}?)'
    r'"price"\s*:\s*"(?P<price>[\d,]+(?:\.\d+)?)"'
    r'(?:\s*,\s*"priceCn"\s*:\s*"(?P<price_cn>[\d,]+(?:\.\d+)?)")?',
    re.S,
)
# Older MedChemExpress pages stored each pack row in a hidden form input:
# value="Metformin;5 mg;HY-B0627;USD 32;metformin;32;621.211;44;1".
_OLD_HIDDEN_RE = re.compile(r'value="([^"]*?;\s*USD\s+[\d,]+(?:\.\d+)?\s*(?:;[^"]*)?)"')
_OLD_USD_RE = re.compile(r"USD\s+([\d,]+(?:\.\d+)?)")
# TargetMol product pages render a plain HTML price table: "10 mg $39 In Stock".
_ROW_RE = re.compile(r"(?is)<tr\b[^>]*>(.*?)</tr\s*>")
_TAG_RE = re.compile(r"(?s)<[^>]+>")
_TABLE_SIZE_RE = re.compile(r"^\s*(\d+(?:\.\d+)?\s*(?:mg|g|kg))\b", re.I)
_TABLE_USD_RE = re.compile(r"(?:US\s*\$|\$|USD)\s*([\d,]+(?:\.\d+)?)")
_TABLE_CNY_RE = re.compile(r"(?:¥|￥|CNY|RMB)\s*([\d,]+(?:\.\d+)?)")

_SOLUTION_MARKER_RE = re.compile(r"mM|mL")


def supplier_identity(product_url: str) -> dict[str, Any] | None:
    """Return vendor/region mapping for an allow-listed supplier URL, else None."""
    parts = urlsplit(product_url or "")
    if parts.scheme != "https":
        return None
    host = (parts.hostname or "").lower()
    identity = SUPPLIER_HOSTS.get(host)
    if identity is None:
        return None
    return {"host": host, **identity}


def _number(raw: str) -> float | None:
    try:
        value = float(raw.replace(",", ""))
    except (AttributeError, ValueError):
        return None
    return value if value > 0 else None


def _clean_size(raw: str) -> str:
    return re.sub(r"\s+", " ", raw.replace("\xa0", " ")).strip()


def parse_archived_prices(markup: str) -> list[dict[str, Any]]:
    """Extract pack prices from an archived supplier product page.

    Returns ``{"pack_size", "price", "currency"}`` rows in page order without
    duplicates. Solution sizes (mM / mL formulations) are skipped because they
    are not comparable reagent packs.
    """
    text = html.unescape(markup or "")
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, str, float]] = set()

    def add(size: str, price: float | None, currency: str) -> None:
        if not size or price is None:
            return
        if _SOLUTION_MARKER_RE.search(size):
            return
        key = (size, currency, price)
        if key in seen:
            return
        seen.add(key)
        rows.append({"pack_size": size, "price": price, "currency": currency})

    for match in _JSON_ROW_RE.finditer(text):
        size = _clean_size(match.group("size"))
        add(size, _number(match.group("price")), "USD")
        if match.group("price_cn"):
            add(size, _number(match.group("price_cn")), "CNY")

    for match in _OLD_HIDDEN_RE.finditer(text):
        parts = match.group(1).split(";")
        if len(parts) < 4:
            continue
        size = _clean_size(parts[1])
        price_match = _OLD_USD_RE.search(parts[3])
        if price_match:
            add(size, _number(price_match.group(1)), "USD")

    for row_html in _ROW_RE.findall(text):
        row_text = _TAG_RE.sub(" ", row_html).replace("\xa0", " ")
        row_text = re.sub(r"\s+", " ", row_text).strip()
        size_match = _TABLE_SIZE_RE.match(row_text)
        if not size_match:
            continue
        size = _clean_size(size_match.group(1))
        usd = _TABLE_USD_RE.search(row_text)
        cny = _TABLE_CNY_RE.search(row_text)
        if usd:
            add(size, _number(usd.group(1)), "USD")
        elif cny:
            add(size, _number(cny.group(1)), "CNY")
    return rows


def parse_cdx_rows(payload: Any) -> list[tuple[str, str]]:
    """Parse a CDX JSON payload (``fl=timestamp,original``) into entries."""
    if not isinstance(payload, list):
        return []
    entries: list[tuple[str, str]] = []
    for row in payload:
        if not isinstance(row, list) or len(row) < 2:
            continue
        timestamp, original = str(row[0]), str(row[1])
        if not re.fullmatch(r"\d{14}", timestamp):
            continue  # header row or malformed record
        entries.append((timestamp, original))
    return entries


def select_snapshots(
    entries: list[tuple[str, str]], max_snapshots: int
) -> list[tuple[str, str]]:
    """Keep at most one snapshot per day, then sample evenly across years."""
    if max_snapshots <= 0 or not entries:
        return []
    per_day: list[tuple[str, str]] = []
    seen_days: set[str] = set()
    for timestamp, original in entries:
        day = timestamp[:8]
        if day in seen_days:
            continue
        seen_days.add(day)
        per_day.append((timestamp, original))
    if len(per_day) <= max_snapshots:
        return per_day
    if max_snapshots == 1:
        return [per_day[0]]
    step = (len(per_day) - 1) / (max_snapshots - 1)
    indices = sorted({round(index * step) for index in range(max_snapshots)})
    return [per_day[index] for index in indices]


def parse_snapshot_time(timestamp: str) -> datetime:
    """Convert a 14-digit Wayback timestamp into an aware UTC datetime."""
    return datetime.strptime(timestamp, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc)


def quotes_from_snapshot(
    rows: list[dict[str, Any]],
    timestamp: str,
    supplier: dict[str, Any],
    product_query: str,
    product_url: str,
) -> list[dict[str, Any]]:
    """Turn parsed archive rows into the quote dicts ``price_archive`` records."""
    quotes: list[dict[str, Any]] = []
    for row in rows:
        currency = row["currency"]
        region = supplier["regions"].get(currency)
        if not region:
            continue
        quotes.append(
            {
                "product": product_query,
                "region": region,
                "grade": "科研试剂（网页存档）",
                "pack_size": row["pack_size"],
                "price": row["price"],
                "currency": currency,
                "availability": "网页存档未标明",
                "vendor": supplier["vendor"],
                "source_url": product_url,
            }
        )
    return quotes


async def backfill_product(
    product_query: str,
    product_url: str,
    *,
    max_snapshots: int = 40,
    delay: float = 1.0,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Fetch archived snapshots of one supplier product page into price_archive."""
    supplier = supplier_identity(product_url)
    if supplier is None:
        raise ValueError("unsupported supplier product URL")

    from resource_registry import price_archive

    parts = urlsplit(product_url)
    cdx_target = f"{parts.hostname}{parts.path}"
    cdx_params = {
        "url": cdx_target,
        "output": "json",
        "filter": "statuscode:200",
        "collapse": "timestamp:8",
        "fl": "timestamp,original",
        "limit": MAX_CDX_ROWS,
    }

    own_client = client is None
    if own_client:
        client = httpx.AsyncClient(
            timeout=60.0,
            follow_redirects=True,
            max_redirects=5,
            headers={"User-Agent": USER_AGENT},
        )
    errors: list[str] = []
    fetched = 0
    inserted = 0
    entries: list[tuple[str, str]] = []
    selected: list[tuple[str, str]] = []
    try:
        response = await client.get(WAYBACK_CDX_URL, params=cdx_params)
        response.raise_for_status()
        entries = parse_cdx_rows(response.json())
        selected = select_snapshots(entries, max_snapshots)
        for index, (timestamp, original) in enumerate(selected):
            snapshot_url = f"{WAYBACK_WEB_URL}/{timestamp}id_/{original}"
            try:
                snapshot_response = await client.get(snapshot_url)
                snapshot_response.raise_for_status()
                final_url = str(getattr(snapshot_response, "url", snapshot_url))
                if urlsplit(final_url).hostname != "web.archive.org":
                    raise ValueError("archive snapshot redirected outside web.archive.org")
                if len(snapshot_response.content) > MAX_ARCHIVE_PAGE_BYTES:
                    raise RuntimeError("archive snapshot exceeded the 4 MiB limit")
                fetched += 1
                rows = parse_archived_prices(snapshot_response.text)
                quotes = quotes_from_snapshot(
                    rows, timestamp, supplier, product_query, product_url
                )
                if quotes:
                    inserted += price_archive.record_quotes(
                        product_query, quotes, observed_at=parse_snapshot_time(timestamp)
                    )
            except (httpx.HTTPError, RuntimeError, ValueError) as exc:
                errors.append(f"{timestamp}: {type(exc).__name__}")
            if delay and index < len(selected) - 1:
                await asyncio.sleep(delay)
    finally:
        if own_client and hasattr(client, "aclose"):
            await client.aclose()

    archive = price_archive.series(product_query)
    return {
        "product_query": product_query,
        "product_url": product_url,
        "snapshots_available": len(entries),
        "snapshots_selected": len(selected),
        "snapshots_fetched": fetched,
        "quotes_inserted": inserted,
        "errors": errors,
        "archive": archive,
    }
