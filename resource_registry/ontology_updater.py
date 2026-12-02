"""Keep the resource ontology and the cockpit indicator list current.

One update run does four bounded things, each of which can fail without
stopping the others:

1. re-apply the seed (``ontology_base.sync_base``);
2. refresh GitHub signals (stars, last push, archived, licence) for the
   catalogue entries that have not been checked for the longest time, and
   derive their maintenance status from those signals;
3. search GitHub with the watch queries attached to capabilities and register
   repositories that pass fixed quality rules; and
4. look for World Bank indicators with broad, recent country coverage and add
   them to the cockpit.

Nothing here installs or executes discovered code. New entries are registered
as ``candidate_unverified`` catalogue nodes. Storage is bounded: every table
keeps one row per resource, text is truncated, and discovery stops when the
database, the free disk space or the number of discovered resources crosses
the limits in ``config/ontology_update.json``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

from resource_registry import ontology_base
from resource_registry import open_resource_ontology as ontology
from resource_registry import db as registry_db
from resource_registry.db import connect

GITHUB_API = "https://api.github.com"
WORLD_BANK_API = "https://api.worldbank.org/v2"
RUN_LOCK_MINUTES = 30
DEFAULTS: dict[str, int] = {
    "interval_hours": 24,
    "signals_per_run": 30,
    "stale_after_months": 24,
    "github_rate_reserve": 5,
    "discovery_queries_per_run": 6,
    "results_per_query": 10,
    "min_stars": 200,
    "max_new_per_query": 3,
    "max_new_resources_per_run": 15,
    "max_discovered_resources_total": 5000,
    "max_purpose_chars": 300,
    "max_db_mb": 1024,
    "min_free_disk_gb": 40,
    "cockpit_checks_per_run": 8,
    "cockpit_new_per_run": 2,
    "cockpit_max_per_layer": 10,
    "cockpit_min_countries": 150,
    "cockpit_max_age_years": 6,
}
LIMITS: dict[str, tuple[int, int]] = {
    "interval_hours": (1, 24 * 30),
    "signals_per_run": (0, 500),
    "stale_after_months": (6, 120),
    "github_rate_reserve": (0, 50),
    "discovery_queries_per_run": (0, 20),
    "results_per_query": (1, 50),
    "min_stars": (10, 1_000_000),
    "max_new_per_query": (1, 50),
    "max_new_resources_per_run": (0, 200),
    "max_discovered_resources_total": (0, 100_000),
    "max_purpose_chars": (40, 1000),
    "max_db_mb": (8, 100_000),
    "min_free_disk_gb": (0, 10_000),
    "cockpit_checks_per_run": (0, 40),
    "cockpit_new_per_run": (0, 10),
    "cockpit_max_per_layer": (1, 40),
    "cockpit_min_countries": (20, 300),
    "cockpit_max_age_years": (1, 30),
}
ACCEPTED_LICENSES_EXCLUDED = {"", "NOASSERTION", "OTHER"}
# Watch queries run in this order of capability prefix, so the biomedical and
# financial core is refreshed before the general technology base.
WATCH_PRIORITY = ("cap.bio", "cap.clinical", "cap.health", "cap.finance", "cap.ts", "cap.econ", "cap.trade")
# World Bank topic ids used to look for new cockpit indicators per layer.
LAYER_TOPICS: dict[str, tuple[int, ...]] = {
    "通用技术底座": (14, 9),
    "地球系统层": (6, 19, 1),
    "能源与资源层": (5,),
    "经济与产业层": (3, 7, 12),
    "贸易与流通层": (21,),
    "社会与治理层": (8, 10, 4),
    "生命科学层": (8, 14),
}
LAYER_META: dict[str, dict[str, str]] = {
    "通用技术底座": {"icon": "⌁", "description": "全球数字连接与科研投入的国家比较；公开统计，不代表实时监测。"},
    "地球系统层": {"icon": "🌍", "description": "空气污染与人均碳排放的环境健康相关指标；公开统计，不代表实时监测。"},
    "能源与资源层": {"icon": "⚡", "description": "可再生能源结构与人均能源使用量；公开统计，不代表实时监测。"},
    "经济与产业层": {"icon": "🏭", "description": "经济发展与制造业结构的国家比较；公开统计，不代表实时监测。"},
    "贸易与流通层": {"icon": "🚚", "description": "商品贸易与高技术出口的国家比较；公开统计，不代表实时监测。"},
    "社会与治理层": {"icon": "🏛️", "description": "卫生支出、医疗服务能力与人口健康指标；公开统计，不代表实时监测。"},
    "生命科学层": {"icon": "🧬", "description": "研发投入与研发人员密度反映科研基础，不等同于生物医学成果或临床证据。"},
}
# (indicator, layer, title, short title, unit) - the hand-picked starting set.
COCKPIT_SEED: tuple[tuple[str, str, str, str, str], ...] = (
    ("IT.NET.USER.ZS", "通用技术底座", "全球互联网使用率", "互联网使用率", "%"),
    ("GB.XPD.RSDV.GD.ZS", "通用技术底座", "全球研发支出占 GDP 比重", "研发支出占 GDP", "%"),
    ("EN.ATM.PM25.MC.M3", "地球系统层", "全球 PM2.5 年均暴露", "PM2.5 暴露", "μg / m³"),
    ("EN.GHG.CO2.PC.CE.AR5", "地球系统层", "全球人均二氧化碳排放", "人均二氧化碳排放", "吨 / 人"),
    ("EG.FEC.RNEW.ZS", "能源与资源层", "全球可再生能源消费占比", "可再生能源消费", "%"),
    ("EG.USE.PCAP.KG.OE", "能源与资源层", "全球人均能源使用量", "人均能源使用量", "千克油当量 / 人"),
    ("NY.GDP.PCAP.CD", "经济与产业层", "全球人均 GDP", "人均 GDP", "美元 / 人"),
    ("NV.IND.MANF.ZS", "经济与产业层", "全球制造业增加值占 GDP 比重", "制造业增加值", "%"),
    ("TG.VAL.TOTL.GD.ZS", "贸易与流通层", "全球商品贸易占 GDP 比重", "商品贸易", "%"),
    ("TX.VAL.TECH.MF.ZS", "贸易与流通层", "全球高技术出口占比", "高技术出口", "%"),
    ("SH.XPD.CHEX.PC.CD", "社会与治理层", "全球人均卫生支出", "人均卫生支出", "美元 / 人"),
    ("SH.XPD.CHEX.GD.ZS", "社会与治理层", "全球卫生支出占 GDP 比重", "卫生支出占 GDP", "%"),
    ("SH.XPD.OOPC.CH.ZS", "社会与治理层", "全球个人自付医疗支出占比", "个人自付医疗支出", "%"),
    ("SP.DYN.LE00.IN", "社会与治理层", "全球预期寿命", "预期寿命", "岁"),
    ("SH.MED.PHYS.ZS", "社会与治理层", "全球医师密度", "医师密度", "人 / 千人"),
    ("SH.MED.BEDS.ZS", "社会与治理层", "全球医院床位密度", "医院床位密度", "张 / 千人"),
    ("SH.IMM.IDPT", "社会与治理层", "全球儿童 DPT 免疫覆盖率", "儿童 DPT 免疫覆盖率", "%"),
    ("GB.XPD.RSDV.GD.ZS", "生命科学层", "全球研发支出占 GDP 比重", "研发支出占 GDP", "%"),
    ("SP.POP.SCIE.RD.P6", "生命科学层", "全球研发人员密度", "研发人员密度", "人 / 百万人"),
)
INDICATOR_ID = re.compile(r"[A-Z0-9]{2,8}(?:\.[A-Z0-9]{1,10}){1,7}")
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS resource_signals (
    entity_id TEXT PRIMARY KEY REFERENCES resource_ontology_entities(entity_id),
    repo_full_name TEXT NOT NULL,
    stars INTEGER,
    forks INTEGER,
    open_issues INTEGER,
    pushed_at TEXT,
    archived INTEGER,
    license_spdx TEXT,
    topics_json TEXT NOT NULL DEFAULT '[]',
    description TEXT NOT NULL DEFAULT '',
    etag TEXT NOT NULL DEFAULT '',
    http_status INTEGER,
    fetched_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS resource_discovery_log (
    entity_id TEXT PRIMARY KEY REFERENCES resource_ontology_entities(entity_id),
    source TEXT NOT NULL,
    query TEXT NOT NULL,
    capability_id TEXT NOT NULL,
    discovered_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ontology_watch_state (
    capability_id TEXT NOT NULL,
    query TEXT NOT NULL,
    last_run_at TEXT,
    last_seen INTEGER NOT NULL DEFAULT 0,
    last_new INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (capability_id, query)
);
CREATE TABLE IF NOT EXISTS ontology_update_runs (
    run_id TEXT PRIMARY KEY,
    trigger_source TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    stats_json TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS cockpit_indicators (
    indicator_id TEXT NOT NULL,
    layer TEXT NOT NULL,
    title TEXT NOT NULL,
    short_title TEXT NOT NULL,
    unit TEXT NOT NULL DEFAULT '',
    title_en TEXT NOT NULL DEFAULT '',
    added_by TEXT NOT NULL,
    added_at TEXT NOT NULL,
    countries INTEGER,
    latest_year INTEGER,
    PRIMARY KEY (indicator_id, layer)
);
CREATE TABLE IF NOT EXISTS cockpit_candidate_checks (
    indicator_id TEXT PRIMARY KEY,
    checked_at TEXT NOT NULL,
    countries INTEGER NOT NULL DEFAULT 0,
    latest_year INTEGER,
    verdict TEXT NOT NULL
);
"""

Translator = Callable[[str], Awaitable[str | None]]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime | None = None) -> str:
    return (moment or _now()).isoformat()


def config_path() -> Path:
    return Path(
        os.getenv(
            "GLOBALBRAIN_ONTOLOGY_UPDATE_CONFIG",
            Path(__file__).resolve().parents[1] / "config" / "ontology_update.json",
        )
    )


def load_config() -> dict[str, int]:
    """Defaults overlaid with the JSON config; every value is clamped to a sane range."""
    config = dict(DEFAULTS)
    try:
        loaded = json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        loaded = {}
    if isinstance(loaded, dict):
        for key, value in loaded.items():
            if key in DEFAULTS and isinstance(value, int) and not isinstance(value, bool):
                low, high = LIMITS[key]
                config[key] = max(low, min(high, value))
    return config


def initialize() -> None:
    ontology_base.initialize()
    with connect() as conn:
        conn.executescript(SCHEMA_SQL)
        now = _iso()
        for indicator_id, layer, title, short_title, unit in COCKPIT_SEED:
            conn.execute(
                """INSERT OR IGNORE INTO cockpit_indicators
                   (indicator_id, layer, title, short_title, unit, added_by, added_at)
                   VALUES (?, ?, ?, ?, ?, 'seed', ?)""",
                (indicator_id, layer, title, short_title, unit, now),
            )


def storage_status(config: dict[str, int] | None = None) -> dict[str, Any]:
    """Current storage use against the configured limits."""
    config = config or load_config()
    database = Path(registry_db.DB_PATH)
    db_bytes = sum(
        path.stat().st_size
        for path in (database, Path(f"{database}-wal"), Path(f"{database}-shm"))
        if path.exists()
    )
    try:
        free_bytes = shutil.disk_usage(database.resolve().parent).free
    except OSError:
        free_bytes = None
    with connect() as conn:
        discovered = (
            conn.execute("SELECT COUNT(*) FROM resource_discovery_log").fetchone()[0]
            if ontology_base._table_exists(conn, "resource_discovery_log")
            else 0
        )
    blocked = []
    if db_bytes > config["max_db_mb"] * 1024 * 1024:
        blocked.append(f"数据库已达 {db_bytes / 1048576:.0f} MB，超过上限 {config['max_db_mb']} MB")
    if free_bytes is not None and free_bytes < config["min_free_disk_gb"] * 1024**3:
        blocked.append(
            f"磁盘剩余 {free_bytes / 1024**3:.1f} GB，低于保护线 {config['min_free_disk_gb']} GB"
        )
    if discovered >= config["max_discovered_resources_total"]:
        blocked.append(
            f"自动发现的资源已达 {discovered} 条，达到上限 {config['max_discovered_resources_total']} 条"
        )
    return {
        "db_mb": round(db_bytes / 1048576, 2),
        "max_db_mb": config["max_db_mb"],
        "free_disk_gb": None if free_bytes is None else round(free_bytes / 1024**3, 1),
        "min_free_disk_gb": config["min_free_disk_gb"],
        "discovered_resources": discovered,
        "max_discovered_resources_total": config["max_discovered_resources_total"],
        "discovery_allowed": not blocked,
        "blocked_reasons": blocked,
    }


def github_headers() -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "BioArk-Ontology-Updater/1.0 (read-only catalogue refresh)",
    }
    token = os.getenv("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def repo_full_name(url: str) -> str | None:
    """``owner/repo`` for a GitHub repository URL; None for organisations or other hosts."""
    normalized = ontology_base._github_url(url or "")
    return normalized.removeprefix("https://github.com/") if normalized else None


def _clean_text(value: Any, maximum: int) -> str:
    if not isinstance(value, str):
        return ""
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", value)
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= maximum else text[: maximum - 1].rstrip() + "…"


def maintenance_status(archived: Any, pushed_at: Any, stale_after_months: int) -> str:
    if archived:
        return "archived"
    try:
        pushed = datetime.fromisoformat(str(pushed_at).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return "unknown"
    if pushed.tzinfo is None:
        pushed = pushed.replace(tzinfo=timezone.utc)
    return "stale" if _now() - pushed > timedelta(days=30.44 * stale_after_months) else "active"


def _rate_limited(response) -> bool:
    if response.status_code == 429:
        return True
    return response.status_code == 403 and response.headers.get("x-ratelimit-remaining") == "0"


def _remaining(response) -> int | None:
    try:
        return int(response.headers.get("x-ratelimit-remaining"))
    except (TypeError, ValueError):
        return None


def _store_signal(conn, entity_id: str, full_name: str, item: dict[str, Any], etag: str, config) -> str:
    license_info = item.get("license") if isinstance(item.get("license"), dict) else {}
    spdx = str(license_info.get("spdx_id") or "")
    topics = [str(topic)[:60] for topic in item.get("topics", [])[:20]] if isinstance(item.get("topics"), list) else []
    status = maintenance_status(item.get("archived"), item.get("pushed_at"), config["stale_after_months"])
    conn.execute(
        """INSERT INTO resource_signals
           (entity_id, repo_full_name, stars, forks, open_issues, pushed_at, archived,
            license_spdx, topics_json, description, etag, http_status, fetched_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 200, ?)
           ON CONFLICT(entity_id) DO UPDATE SET
               repo_full_name = excluded.repo_full_name, stars = excluded.stars,
               forks = excluded.forks, open_issues = excluded.open_issues,
               pushed_at = excluded.pushed_at, archived = excluded.archived,
               license_spdx = excluded.license_spdx, topics_json = excluded.topics_json,
               description = excluded.description, etag = excluded.etag,
               http_status = 200, fetched_at = excluded.fetched_at""",
        (
            entity_id,
            full_name,
            item.get("stargazers_count") if isinstance(item.get("stargazers_count"), int) else None,
            item.get("forks_count") if isinstance(item.get("forks_count"), int) else None,
            item.get("open_issues_count") if isinstance(item.get("open_issues_count"), int) else None,
            item.get("pushed_at") if isinstance(item.get("pushed_at"), str) else None,
            int(bool(item.get("archived"))),
            spdx,
            json.dumps(topics, ensure_ascii=False),
            _clean_text(item.get("description"), config["max_purpose_chars"]),
            etag,
            _iso(),
        ),
    )
    conn.execute(
        """UPDATE open_resource_registry SET maintenance_status = ?,
               license = CASE WHEN ? NOT IN ('', 'NOASSERTION', 'OTHER') THEN ? ELSE license END,
               updated_at = ?
           WHERE resource_id = ?""",
        (status, spdx, spdx, _iso(), entity_id),
    )
    return status


async def refresh_signals(client, config: dict[str, int]) -> dict[str, Any]:
    """Refresh GitHub metadata for the least recently checked repositories."""
    stats = {"checked": 0, "updated": 0, "unchanged": 0, "missing": 0, "errors": 0, "rate_limited": False}
    if config["signals_per_run"] <= 0:
        return stats
    with connect() as conn:
        rows = conn.execute(
            """SELECT r.resource_id, r.github_url, COALESCE(s.etag, '') AS etag
               FROM open_resource_registry r
               LEFT JOIN resource_signals s ON s.entity_id = r.resource_id
               WHERE r.github_url != ''
               ORDER BY (s.fetched_at IS NOT NULL), s.fetched_at
               LIMIT ?""",
            (config["signals_per_run"],),
        ).fetchall()
    headers = github_headers()
    for row in rows:
        full_name = repo_full_name(row["github_url"])
        if not full_name:
            continue
        request_headers = dict(headers)
        if row["etag"]:
            request_headers["If-None-Match"] = row["etag"]
        try:
            response = await client.get(f"{GITHUB_API}/repos/{full_name}", headers=request_headers)
            if response.status_code in (301, 302, 307) and str(
                response.headers.get("location", "")
            ).startswith(f"{GITHUB_API}/"):
                response = await client.get(response.headers["location"], headers=headers)
        except Exception:  # noqa: BLE001 - one unreachable repository must not stop the run
            stats["errors"] += 1
            continue
        if _rate_limited(response):
            stats["rate_limited"] = True
            break
        stats["checked"] += 1
        with connect() as conn:
            if response.status_code == 304:
                stats["unchanged"] += 1
                conn.execute(
                    "UPDATE resource_signals SET fetched_at = ? WHERE entity_id = ?",
                    (_iso(), row["resource_id"]),
                )
            elif response.status_code == 200:
                try:
                    item = response.json()
                except ValueError:
                    item = None
                if not isinstance(item, dict):
                    stats["errors"] += 1
                    continue
                _store_signal(
                    conn,
                    row["resource_id"],
                    str(item.get("full_name") or full_name),
                    item,
                    str(response.headers.get("etag", "")),
                    config,
                )
                stats["updated"] += 1
            else:
                missing = response.status_code in (404, 410, 451)
                stats["missing" if missing else "errors"] += 1
                conn.execute(
                    """INSERT INTO resource_signals (entity_id, repo_full_name, http_status, fetched_at)
                       VALUES (?, ?, ?, ?)
                       ON CONFLICT(entity_id) DO UPDATE SET
                           http_status = excluded.http_status, fetched_at = excluded.fetched_at""",
                    (row["resource_id"], full_name, response.status_code, _iso()),
                )
                if missing:
                    conn.execute(
                        "UPDATE open_resource_registry SET maintenance_status = 'missing' WHERE resource_id = ?",
                        (row["resource_id"],),
                    )
        remaining = _remaining(response)
        if remaining is not None and remaining <= config["github_rate_reserve"]:
            stats["rate_limited"] = True
            break
    return stats


def _watch_queries() -> list[tuple[str, str]]:
    seed = ontology_base.load_seed()
    return [
        (row["id"], query)
        for row in seed["capabilities"]
        for query in row.get("w", [])
        if isinstance(query, str) and query.strip()
    ]


def _search_query(query: str, config: dict[str, int]) -> str:
    cutoff = (_now() - timedelta(days=365)).date().isoformat()
    return f"{query.strip()} stars:>={config['min_stars']} pushed:>{cutoff} archived:false fork:false"


def repository_rejection(item: dict[str, Any], config: dict[str, int]) -> str | None:
    """Fixed quality rules for auto-registration; returns the reason for a rejection."""
    if not isinstance(item, dict) or not isinstance(item.get("full_name"), str):
        return "malformed"
    if not re.fullmatch(r"[A-Za-z0-9_.\-]{1,100}/[A-Za-z0-9_.\-]{1,100}", item["full_name"]):
        return "malformed"
    if item.get("archived") or item.get("disabled"):
        return "archived"
    if item.get("fork"):
        return "fork"
    if re.search(r"(?i)(^|[-_/])awesome([-_]|$)", item["full_name"]):
        return "link_list_not_tool"
    if not isinstance(item.get("stargazers_count"), int) or item["stargazers_count"] < config["min_stars"]:
        return "too_few_stars"
    license_info = item.get("license") if isinstance(item.get("license"), dict) else {}
    if str(license_info.get("spdx_id") or "") in ACCEPTED_LICENSES_EXCLUDED:
        return "no_recognised_license"
    if maintenance_status(False, item.get("pushed_at"), config["stale_after_months"]) != "active":
        return "stale"
    if not _clean_text(item.get("description"), 400):
        return "no_description"
    return None


async def discover_resources(client, config: dict[str, int], storage: dict[str, Any]) -> dict[str, Any]:
    """Run the stalest watch queries and register repositories that pass the rules."""
    stats: dict[str, Any] = {
        "queries": 0,
        "seen": 0,
        "registered": 0,
        "duplicates": 0,
        "rejected": {},
        "rate_limited": False,
        "skipped_reason": None,
        "new": [],
    }
    if not storage["discovery_allowed"]:
        stats["skipped_reason"] = "；".join(storage["blocked_reasons"])
        return stats
    budget = min(
        config["max_new_resources_per_run"],
        config["max_discovered_resources_total"] - storage["discovered_resources"],
    )
    if budget <= 0 or config["discovery_queries_per_run"] <= 0:
        stats["skipped_reason"] = "本轮发现配额为 0"
        return stats

    seed = ontology_base.load_seed()
    capabilities = {row["id"]: row for row in seed["capabilities"]}
    layers = {row["c"]: row["n"] for row in seed["modules"] if row.get("layer")}
    watch = _watch_queries()
    with connect() as conn:
        for capability_id, query in watch:
            conn.execute(
                "INSERT OR IGNORE INTO ontology_watch_state(capability_id, query) VALUES (?, ?)",
                (capability_id, query),
            )
        known = {(capability_id, query) for capability_id, query in watch}
        def priority(capability_id: str) -> int:
            return next(
                (
                    index
                    for index, prefix in enumerate(WATCH_PRIORITY)
                    if capability_id.startswith(prefix)
                ),
                len(WATCH_PRIORITY),
            )

        due = sorted(
            (
                (row["last_run_at"] or "", priority(row["capability_id"]), row["capability_id"], row["query"])
                for row in conn.execute(
                    "SELECT capability_id, query, last_run_at FROM ontology_watch_state"
                ).fetchall()
                if (row["capability_id"], row["query"]) in known
            )
        )[: config["discovery_queries_per_run"]]
        due = [(capability_id, query) for _at, _rank, capability_id, query in due]
        existing = {
            str(row["github_url"]).casefold()
            for row in conn.execute(
                "SELECT github_url FROM open_resource_registry WHERE github_url != ''"
            ).fetchall()
        } | {
            str(row["official_url"]).casefold().rstrip("/")
            for row in conn.execute(
                "SELECT official_url FROM open_resource_registry WHERE official_url != ''"
            ).fetchall()
        }

    headers = github_headers()
    for capability_id, query in due:
        if budget <= 0 or stats["rate_limited"]:
            break
        seen = new = 0
        error = ""
        try:
            response = await client.get(
                f"{GITHUB_API}/search/repositories",
                params={"q": _search_query(query, config), "per_page": config["results_per_query"]},
                headers=headers,
            )
            if _rate_limited(response):
                stats["rate_limited"] = True
                break
            if response.status_code != 200:
                raise RuntimeError(f"GitHub search returned HTTP {response.status_code}")
            items = response.json().get("items")
            if not isinstance(items, list):
                raise RuntimeError("GitHub search returned an unexpected response shape")
        except Exception as exc:  # noqa: BLE001
            items = []
            error = f"{type(exc).__name__}: {exc}"[:300]
        stats["queries"] += 1
        capability = capabilities[capability_id]
        for item in items:
            if budget <= 0 or new >= config["max_new_per_query"]:
                break
            seen += 1
            reason = repository_rejection(item, config)
            if reason:
                stats["rejected"][reason] = stats["rejected"].get(reason, 0) + 1
                continue
            html_url = f"https://github.com/{item['full_name']}"
            if html_url.casefold() in existing:
                stats["duplicates"] += 1
                continue
            purpose = _clean_text(item.get("description"), config["max_purpose_chars"])
            spdx = item["license"]["spdx_id"]
            payload = {
                "resource_name": item["full_name"],
                "resource_type": "Repository",
                "purpose": purpose,
                "provider": item["full_name"].split("/")[0],
                "official_url": html_url,
                "github_url": html_url,
                "domains": [layers[code] for code in capability.get("d", []) if code in layers],
                "capabilities": [capability["n"]],
                "access_method": "source_repository",
                "authentication": "none",
                "pricing_model": "open_source_local",
                "license": spdx,
                "maintenance_status": "active",
                "security_risk": "unreviewed third-party code; not installed or executed",
                "confidence": 0.3,
                "validation_status": "candidate_unverified",
                "verification_evidence": [
                    {
                        "url": html_url,
                        "claim": (
                            f"GitHub metadata at discovery: {item['stargazers_count']} stars, "
                            f"last push {item.get('pushed_at')}, licence {spdx}"
                        ),
                        "method": "catalog_metadata",
                        "result": "observed",
                    }
                ],
            }
            try:
                registered = ontology.register_resource(payload)
            except ValueError as exc:
                if "already registered" in str(exc):
                    stats["duplicates"] += 1
                else:
                    stats["rejected"]["invalid"] = stats["rejected"].get("invalid", 0) + 1
                continue
            existing.add(html_url.casefold())
            with connect() as conn:
                _store_signal(conn, registered["resource_id"], item["full_name"], item, "", config)
                conn.execute(
                    """INSERT OR IGNORE INTO resource_discovery_log
                       (entity_id, source, query, capability_id, discovered_at)
                       VALUES (?, 'github_search', ?, ?, ?)""",
                    (registered["resource_id"], query, capability_id, _iso()),
                )
            budget -= 1
            new += 1
            stats["registered"] += 1
            stats["new"].append(
                {
                    "name": item["full_name"],
                    "capability": capability["n"],
                    "stars": item["stargazers_count"],
                    "url": html_url,
                }
            )
        stats["seen"] += seen
        with connect() as conn:
            conn.execute(
                """UPDATE ontology_watch_state SET last_run_at = ?, last_seen = ?, last_new = ?,
                       last_error = ? WHERE capability_id = ? AND query = ?""",
                (_iso(), seen, new, error, capability_id, query),
            )
    return stats


def split_indicator_name(name: str) -> tuple[str, str]:
    """Split "Life expectancy at birth, total (years)" into a title and a unit."""
    text = _clean_text(name, 200)
    match = re.fullmatch(r"(.*\S)\s*\(([^()]{1,60})\)", text)
    return (match.group(1), match.group(2)) if match else (text, "")


def _indicator_candidate_ok(indicator_id: Any, name: Any) -> bool:
    if not isinstance(indicator_id, str) or not INDICATOR_ID.fullmatch(indicator_id):
        return False
    if not isinstance(name, str) or not 8 <= len(name.strip()) <= 90:
        return False
    # Sex- and age-disaggregated variants crowd out headline indicators.
    return not re.search(r"\.(FE|MA|Q[1-5]|[0-9]{4})(\.|$)", indicator_id)


async def discover_cockpit_indicators(
    client, config: dict[str, int], translate: Translator | None = None
) -> dict[str, Any]:
    """Add World Bank indicators with broad, recent country coverage to the cockpit."""
    stats: dict[str, Any] = {"checked": 0, "added": 0, "new": [], "errors": 0}
    if config["cockpit_new_per_run"] <= 0 or config["cockpit_checks_per_run"] <= 0:
        return stats
    with connect() as conn:
        counts = {layer: 0 for layer in LAYER_TOPICS}
        for row in conn.execute(
            "SELECT layer, COUNT(*) AS n FROM cockpit_indicators GROUP BY layer"
        ).fetchall():
            if row["layer"] in counts:
                counts[row["layer"]] = row["n"]
        used = {row[0] for row in conn.execute("SELECT indicator_id FROM cockpit_indicators").fetchall()}
        checked = {
            row[0] for row in conn.execute("SELECT indicator_id FROM cockpit_candidate_checks").fetchall()
        }
    year_floor = _now().year - config["cockpit_max_age_years"]
    checks_left = config["cockpit_checks_per_run"]
    for layer in sorted(counts, key=lambda name: (counts[name], name)):
        if stats["added"] >= config["cockpit_new_per_run"] or checks_left <= 0:
            break
        if counts[layer] >= config["cockpit_max_per_layer"]:
            continue
        added_here = False
        for topic in LAYER_TOPICS[layer]:
            if added_here or checks_left <= 0:
                break
            try:
                response = await client.get(
                    f"{WORLD_BANK_API}/topic/{topic}/indicator",
                    params={"format": "json", "per_page": 400, "source": 2},
                )
                listing = response.json() if response.status_code == 200 else None
                candidates = listing[1] if isinstance(listing, list) and len(listing) > 1 else []
            except Exception:  # noqa: BLE001
                stats["errors"] += 1
                continue
            for candidate in candidates or []:
                if added_here or checks_left <= 0:
                    break
                indicator_id = candidate.get("id") if isinstance(candidate, dict) else None
                name = candidate.get("name") if isinstance(candidate, dict) else None
                if (
                    not _indicator_candidate_ok(indicator_id, name)
                    or indicator_id in used
                    or indicator_id in checked
                ):
                    continue
                checks_left -= 1
                stats["checked"] += 1
                countries = 0
                latest_year = None
                try:
                    data = await client.get(
                        f"{WORLD_BANK_API}/country/all/indicator/{indicator_id}",
                        params={"format": "json", "per_page": 400, "mrnev": 1},
                    )
                    body = data.json() if data.status_code == 200 else None
                    rows = body[1] if isinstance(body, list) and len(body) > 1 else []
                except Exception:  # noqa: BLE001
                    stats["errors"] += 1
                    continue
                for row in rows or []:
                    if not isinstance(row, dict):
                        continue
                    year = str(row.get("date") or "")
                    value = row.get("value")
                    if (
                        len(str(row.get("countryiso3code") or "")) == 3
                        and isinstance(value, (int, float))
                        and not isinstance(value, bool)
                        and year.isdigit()
                        and int(year) >= year_floor
                    ):
                        countries += 1
                        latest_year = max(latest_year or 0, int(year))
                accepted = countries >= config["cockpit_min_countries"]
                checked.add(indicator_id)
                title_en, unit = split_indicator_name(name)
                title = title_en
                if accepted and translate is not None:
                    try:
                        translated = await translate(title_en)
                    except Exception:  # noqa: BLE001
                        translated = None
                    translated = _clean_text(translated, 40)
                    if translated and re.search(r"[㐀-鿿]", translated):
                        title = translated
                with connect() as conn:
                    conn.execute(
                        """INSERT OR REPLACE INTO cockpit_candidate_checks
                           (indicator_id, checked_at, countries, latest_year, verdict)
                           VALUES (?, ?, ?, ?, ?)""",
                        (
                            indicator_id,
                            _iso(),
                            countries,
                            latest_year,
                            "accepted" if accepted else "insufficient_coverage",
                        ),
                    )
                    if accepted:
                        conn.execute(
                            """INSERT OR IGNORE INTO cockpit_indicators
                               (indicator_id, layer, title, short_title, unit, title_en,
                                added_by, added_at, countries, latest_year)
                               VALUES (?, ?, ?, ?, ?, ?, 'auto', ?, ?, ?)""",
                            (
                                indicator_id,
                                layer,
                                title,
                                title,
                                unit,
                                title_en,
                                _iso(),
                                countries,
                                latest_year,
                            ),
                        )
                if accepted:
                    used.add(indicator_id)
                    added_here = True
                    stats["added"] += 1
                    stats["new"].append(
                        {
                            "indicator": indicator_id,
                            "layer": layer,
                            "title": title,
                            "countries": countries,
                            "latest_year": latest_year,
                        }
                    )
    return stats


def cockpit_config(new_within_days: int = 14) -> dict[str, Any]:
    """Layer and indicator configuration served to the cockpit page."""
    initialize()
    threshold = _iso(_now() - timedelta(days=new_within_days))
    with connect() as conn:
        rows = conn.execute(
            """SELECT indicator_id, layer, title, short_title, unit, title_en, added_by, added_at,
                      countries, latest_year
               FROM cockpit_indicators ORDER BY (added_by != 'seed'), rowid"""
        ).fetchall()
    layers = {name: {**meta, "indicators": []} for name, meta in LAYER_META.items()}
    indicators: dict[str, Any] = {}
    for row in rows:
        if row["layer"] not in layers:
            continue
        layers[row["layer"]]["indicators"].append(row["indicator_id"])
        is_new = row["added_by"] == "auto" and row["added_at"] >= threshold
        current = indicators.get(row["indicator_id"])
        if current is None or row["added_by"] == "seed":
            indicators[row["indicator_id"]] = {
                "title": row["title"],
                "shortTitle": row["short_title"],
                "unit": row["unit"],
                "titleEn": row["title_en"],
                "addedBy": row["added_by"],
                "addedAt": row["added_at"],
                "isNew": is_new,
            }
    return {
        "layers": layers,
        "indicators": indicators,
        "auto_added": sum(1 for row in rows if row["added_by"] == "auto"),
        "version": len(rows),
    }


def cockpit_indicator(indicator_id: str) -> dict[str, str] | None:
    """Label and unit for an indicator the cockpit is allowed to request."""
    if not isinstance(indicator_id, str) or not INDICATOR_ID.fullmatch(indicator_id):
        return None
    initialize()
    with connect() as conn:
        row = conn.execute(
            """SELECT short_title, unit FROM cockpit_indicators WHERE indicator_id = ?
               ORDER BY (added_by != 'seed') LIMIT 1""",
            (indicator_id,),
        ).fetchone()
    return {"label": row["short_title"], "unit": row["unit"]} if row else None


def recent_discoveries(limit: int = 20) -> list[dict[str, Any]]:
    initialize()
    with connect() as conn:
        rows = conn.execute(
            """SELECT e.name, e.purpose, r.official_url, r.license, r.maintenance_status,
                      d.capability_id, d.discovered_at, s.stars, s.pushed_at,
                      (SELECT ce.name FROM ontology_codes c
                       JOIN resource_ontology_entities ce ON ce.entity_id = c.entity_id
                       WHERE c.scheme = 'capability' AND c.code = d.capability_id) AS capability
               FROM resource_discovery_log d
               JOIN resource_ontology_entities e ON e.entity_id = d.entity_id
               LEFT JOIN open_resource_registry r ON r.resource_id = d.entity_id
               LEFT JOIN resource_signals s ON s.entity_id = d.entity_id
               ORDER BY d.discovered_at DESC LIMIT ?""",
            (max(1, min(int(limit), 100)),),
        ).fetchall()
    return [dict(row) for row in rows]


def _last_run(conn, only_finished: bool = False) -> dict[str, Any] | None:
    row = conn.execute(
        f"""SELECT run_id, trigger_source, status, started_at, finished_at, stats_json
            FROM ontology_update_runs
            {"WHERE status != 'running'" if only_finished else ''}
            ORDER BY started_at DESC LIMIT 1"""
    ).fetchone()
    if row is None:
        return None
    return {**{key: row[key] for key in row.keys() if key != "stats_json"}, "stats": json.loads(row["stats_json"])}


def is_due(config: dict[str, int] | None = None) -> bool:
    """True when no run finished within the configured interval."""
    config = config or load_config()
    initialize()
    with connect() as conn:
        last = _last_run(conn, only_finished=True)
    if last is None or not last.get("finished_at"):
        return True
    finished = datetime.fromisoformat(last["finished_at"])
    return _now() - finished >= timedelta(hours=config["interval_hours"])


def status() -> dict[str, Any]:
    """Everything the dashboard needs to show the state of the update mechanism."""
    config = load_config()
    initialize()
    with connect() as conn:
        last = _last_run(conn)
        finished = _last_run(conn, only_finished=True)
        signals = conn.execute(
            """SELECT COUNT(*) AS tracked,
                      SUM(CASE WHEN http_status = 200 THEN 1 ELSE 0 END) AS with_data
               FROM resource_signals"""
        ).fetchone()
        trackable = conn.execute(
            "SELECT COUNT(*) FROM open_resource_registry WHERE github_url != ''"
        ).fetchone()[0]
        watch = conn.execute(
            "SELECT COUNT(*) AS n, SUM(last_run_at IS NOT NULL) AS run FROM ontology_watch_state"
        ).fetchone()
    next_due = None
    if finished and finished.get("finished_at"):
        next_due = _iso(
            datetime.fromisoformat(finished["finished_at"]) + timedelta(hours=config["interval_hours"])
        )
    return {
        "last_run": last,
        "last_finished_run": finished,
        "next_due_at": next_due,
        "due": finished is None or (next_due is not None and next_due <= _iso()),
        "interval_hours": config["interval_hours"],
        "signals": {
            "trackable_repositories": trackable,
            "tracked": signals["tracked"] or 0,
            "with_data": signals["with_data"] or 0,
        },
        "watch_queries": {"total": len(_watch_queries()), "run_at_least_once": watch["run"] or 0},
        "storage": storage_status(config),
        "github_token_configured": bool(os.getenv("GITHUB_TOKEN", "").strip()),
        "config": config,
    }


async def run_update(
    trigger: str = "manual", translate: Translator | None = None, client=None
) -> dict[str, Any]:
    """Run one bounded update. Safe to call concurrently: a second call returns immediately."""
    config = load_config()
    initialize()
    run_id = str(uuid.uuid4())
    started = _now()
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        running = conn.execute(
            "SELECT started_at FROM ontology_update_runs WHERE status = 'running' ORDER BY started_at DESC LIMIT 1"
        ).fetchone()
        if running and started - datetime.fromisoformat(running["started_at"]) < timedelta(
            minutes=RUN_LOCK_MINUTES
        ):
            return {"status": "already_running", "started_at": running["started_at"]}
        conn.execute(
            "UPDATE ontology_update_runs SET status = 'abandoned', finished_at = ? WHERE status = 'running'",
            (_iso(started),),
        )
        conn.execute(
            """INSERT INTO ontology_update_runs (run_id, trigger_source, status, started_at)
               VALUES (?, ?, 'running', ?)""",
            (run_id, str(trigger)[:40], _iso(started)),
        )

    stats: dict[str, Any] = {}
    errors: dict[str, str] = {}

    async def step(name, action):
        try:
            stats[name] = await action()
        except Exception as exc:  # noqa: BLE001 - later steps still run
            errors[name] = f"{type(exc).__name__}: {exc}"[:300]

    async def base():
        result = ontology_base.sync_base()
        return {key: result.get(key) for key in ("skipped", "capability_coverage_pct", "industries", "capabilities")}

    async def run_steps(http):
        await step("base", base)
        await step("signals", lambda: refresh_signals(http, config))
        storage = storage_status(config)
        stats["storage"] = storage
        await step("discovery", lambda: discover_resources(http, config, storage))
        await step("cockpit", lambda: discover_cockpit_indicators(http, config, translate))
        stats["builtin_tools"] = ontology_base.refresh_builtin_tool_status()

    try:
        if client is not None:
            await run_steps(client)
        else:
            import httpx

            async with httpx.AsyncClient(timeout=30.0, follow_redirects=False) as http:
                await run_steps(http)
    finally:
        outcome = "failed" if len(errors) >= 4 else ("partial" if errors else "success")
        if errors:
            stats["errors"] = errors
        finished = _iso()
        with connect() as conn:
            conn.execute(
                "UPDATE ontology_update_runs SET status = ?, finished_at = ?, stats_json = ? WHERE run_id = ?",
                (outcome, finished, json.dumps(stats, ensure_ascii=False), run_id),
            )
            conn.execute(
                """DELETE FROM ontology_update_runs WHERE run_id NOT IN (
                       SELECT run_id FROM ontology_update_runs ORDER BY started_at DESC LIMIT 50)"""
            )
    return {
        "status": outcome,
        "run_id": run_id,
        "trigger": trigger,
        "started_at": _iso(started),
        "finished_at": finished,
        "stats": stats,
    }
