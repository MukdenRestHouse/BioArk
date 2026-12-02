"""Seeded base of the resource ontology: layers, modules, industries, capabilities.

The legacy catalogue only knew "resource belongs to one of seven layers". This
module adds the compact, version-controlled base that makes the catalogue
navigable by what a resource can do and which industry it serves:

* seven layers and their 42 modules (``Domain`` nodes, ``PART_OF``),
* every section and division of GB/T 4754-2017 plus the groups relevant to
  biomedicine (``Industry`` nodes), and
* a controlled capability vocabulary (``Capability`` nodes).

Seed files in ``ontology/seed`` hold only a code, a name and a one-line purpose
per node. Catalogue resources are linked to the base by deterministic rules, so
the mapping is reproducible and costs no model calls. ``sync_base`` is
idempotent and does nothing when neither the seed nor the catalogue changed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from resource_registry import open_resource_ontology as ontology
from resource_registry.db import connect

RULES_VERSION = 3
MAX_CAPABILITIES_PER_RESOURCE = 4
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS ontology_codes (
    scheme TEXT NOT NULL,
    code TEXT NOT NULL,
    entity_id TEXT NOT NULL REFERENCES resource_ontology_entities(entity_id),
    PRIMARY KEY (scheme, code)
);
CREATE INDEX IF NOT EXISTS ontology_codes_entity ON ontology_codes(entity_id);
CREATE TABLE IF NOT EXISTS ontology_seed_state (
    name TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    applied_at TEXT NOT NULL,
    stats_json TEXT NOT NULL DEFAULT '{}'
);
"""


def seed_dir() -> Path:
    return Path(
        os.getenv(
            "GLOBALBRAIN_ONTOLOGY_SEED_DIR",
            Path(__file__).resolve().parents[1] / "ontology" / "seed",
        )
    )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError as exc:
            raise ValueError(f"{path.name}:{number} is not valid JSON: {exc}") from exc
        if not isinstance(row, dict):
            raise ValueError(f"{path.name}:{number} must be a JSON object")
        rows.append(row)
    return rows


def load_seed() -> dict[str, Any]:
    """Read and validate the three seed files."""
    directory = seed_dir()
    industries = _read_jsonl(directory / "industries.jsonl")
    capabilities = _read_jsonl(directory / "capabilities.jsonl")
    modules = _read_jsonl(directory / "modules.jsonl")

    industry_codes = [row.get("c") for row in industries]
    if len(set(industry_codes)) != len(industry_codes):
        raise ValueError("industries.jsonl contains duplicate codes")
    known = set(industry_codes)
    for row in industries:
        if not row.get("c") or not row.get("n"):
            raise ValueError("Every industry needs a code and a name")
        if row.get("up") and row["up"] not in known:
            raise ValueError(f"Industry {row['c']} has unknown parent {row['up']}")
        if not row.get("up") and not row.get("d"):
            raise ValueError(f"Industry section {row['c']} must name its layers")

    capability_ids = [row.get("id") for row in capabilities]
    if len(set(capability_ids)) != len(capability_ids):
        raise ValueError("capabilities.jsonl contains duplicate ids")
    names = [row.get("n") for row in capabilities]
    if len(set(names)) != len(names):
        raise ValueError("capabilities.jsonl contains duplicate names")
    for row in capabilities:
        if not row.get("id") or not row.get("n") or not row.get("p"):
            raise ValueError("Every capability needs an id, a name and a purpose")
        if row.get("up") and row["up"] not in set(capability_ids):
            raise ValueError(f"Capability {row['id']} has unknown parent {row['up']}")

    for row in modules:
        for code in row.get("i", []):
            if code not in known:
                raise ValueError(f"Module {row.get('c')} references unknown industry {code}")
    tools_path = directory / "builtin_tools.jsonl"
    tools = _read_jsonl(tools_path) if tools_path.exists() else []
    for row in tools:
        if not row.get("server") or not row.get("tool") or not row.get("p"):
            raise ValueError("Every built-in tool needs a server, a tool name and a purpose")
        for capability_id in row.get("cap", []):
            if capability_id not in set(capability_ids):
                raise ValueError(
                    f"Built-in tool {row['tool']} references unknown capability {capability_id}"
                )
    return {
        "industries": industries,
        "capabilities": capabilities,
        "modules": modules,
        "builtin_tools": tools,
    }


def _seed_fingerprint(resource_count: int) -> str:
    digest = hashlib.sha256()
    for name in ("industries.jsonl", "capabilities.jsonl", "modules.jsonl", "builtin_tools.jsonl"):
        path = seed_dir() / name
        if path.exists():
            digest.update(path.read_bytes())
    digest.update(f"rules={RULES_VERSION};resources={resource_count}".encode())
    return digest.hexdigest()


def initialize() -> None:
    ontology.initialize()
    with connect() as conn:
        conn.executescript(SCHEMA_SQL)


def _set_code(conn, scheme: str, code: str, entity_id: str) -> None:
    conn.execute(
        """INSERT INTO ontology_codes(scheme, code, entity_id) VALUES (?, ?, ?)
           ON CONFLICT(scheme, code) DO UPDATE SET entity_id = excluded.entity_id""",
        (scheme, code, entity_id),
    )


def _link(conn, subject_id: str, predicate: str, object_id: str) -> None:
    if subject_id == object_id:
        return
    conn.execute(
        """INSERT OR IGNORE INTO resource_ontology_relations
           (relation_id, subject_id, predicate, object_id, created_at)
           VALUES (?, ?, ?, ?, ?)""",
        (str(uuid.uuid4()), subject_id, predicate, object_id, _now()),
    )


def industry_display_names(industries: list[dict[str, Any]]) -> dict[str, str]:
    """GB/T 4754 reuses names across levels (K 房地产业 / 70 房地产业), so the
    section letter and code are part of the node name: ``C27 医药制造业``."""
    by_code = {row["c"]: row for row in industries}

    def section(code: str) -> str:
        row = by_code[code]
        while row.get("up"):
            row = by_code[row["up"]]
        return row["c"]

    names = {}
    for row in industries:
        code = row["c"]
        prefix = code if not row.get("up") else f"{section(code)}{code}"
        names[code] = f"{prefix} {row['n']}"
    return names


def _industry_layers(industries: list[dict[str, Any]]) -> dict[str, list[str]]:
    by_code = {row["c"]: row for row in industries}
    layers = {}
    for row in industries:
        current = row
        while not current.get("d") and current.get("up"):
            current = by_code[current["up"]]
        layers[row["c"]] = list(current.get("d", []))
    return layers


def _github_url(source_url: str) -> str:
    candidate = (source_url or "").strip()
    if not candidate:
        return ""
    if "://" not in candidate:
        candidate = "https://" + candidate
    parsed = urlsplit(candidate)
    if (parsed.hostname or "").casefold() not in {"github.com", "www.github.com"}:
        return ""
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 2 or not all(re.fullmatch(r"[A-Za-z0-9_.\-]{1,100}", part) for part in parts[:2]):
        return ""
    return f"https://github.com/{parts[0]}/{parts[1].removesuffix('.git')}"


def score_capabilities(text: str, capabilities: list[dict[str, Any]]) -> list[tuple[str, int]]:
    """Rank capabilities by how many of their keywords occur in ``text``.

    ASCII keywords must match whole words (``var`` must not hit "variant");
    Chinese keywords match as substrings.
    """
    lowered = text.casefold()
    scores = []
    for row in capabilities:
        hits = 0
        for keyword in row.get("k", []):
            key = keyword.casefold()
            if key.isascii():
                if re.search(rf"(?<![a-z0-9]){re.escape(key)}", lowered) and (
                    len(key) > 3 or re.search(rf"(?<![a-z0-9]){re.escape(key)}(?![a-z0-9])", lowered)
                ):
                    hits += 1
            elif key in lowered:
                hits += 1
        if hits:
            scores.append((row["id"], hits))
    return sorted(scores, key=lambda item: (-item[1], item[0]))


def sync_base(force: bool = False) -> dict[str, Any]:
    """Apply the seed and link catalogue resources to it. Idempotent."""
    seed = load_seed()
    ontology.sync_existing_resource_catalog()
    initialize()
    with connect() as conn:
        tables = {
            row["name"]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
        has_catalog = "resources" in tables
        resource_count = (
            conn.execute("SELECT COUNT(*) FROM resources").fetchone()[0] if has_catalog else 0
        )
        fingerprint = _seed_fingerprint(resource_count)
        state = conn.execute(
            "SELECT fingerprint, stats_json FROM ontology_seed_state WHERE name = 'base'"
        ).fetchone()
        skipped_stats = (
            json.loads(state["stats_json"])
            if state and state["fingerprint"] == fingerprint and not force
            else None
        )
    if skipped_stats is not None:
        refresh_builtin_tool_status()
        return {**skipped_stats, "skipped": True}
    with connect() as conn:

        layer_ids: dict[str, str] = {}
        module_ids: dict[str, str] = {}
        module_industries: dict[str, list[str]] = {}
        for row in seed["modules"]:
            if row.get("layer"):
                entity_id = ontology._upsert_entity(conn, "Domain", row["n"], row.get("p", ""))
                layer_ids[row["c"]] = entity_id
                _set_code(conn, "layer", row["c"], entity_id)
            else:
                module_industries[row["c"]] = list(row.get("i", []))

        columns = (
            {row["name"] for row in conn.execute("PRAGMA table_info(resources)").fetchall()}
            if has_catalog
            else set()
        )
        if {"module_code", "module_name", "domain_code"}.issubset(columns):
            for row in conn.execute(
                """SELECT DISTINCT module_code, module_name, domain_code FROM resources
                   WHERE COALESCE(module_code, '') != '' AND COALESCE(module_name, '') != ''"""
            ).fetchall():
                entity_id = ontology._upsert_entity(conn, "Domain", row["module_name"], "")
                module_ids[row["module_code"]] = entity_id
                _set_code(conn, "module", row["module_code"], entity_id)
                if row["domain_code"] in layer_ids:
                    _link(conn, entity_id, "PART_OF", layer_ids[row["domain_code"]])

        industry_names = industry_display_names(seed["industries"])
        industry_layers = _industry_layers(seed["industries"])
        industry_ids: dict[str, str] = {}
        for row in seed["industries"]:
            entity_id = ontology._upsert_entity(
                conn, "Industry", industry_names[row["c"]], row.get("p", "")
            )
            industry_ids[row["c"]] = entity_id
            _set_code(conn, "industry", row["c"], entity_id)
        for row in seed["industries"]:
            if row.get("up"):
                _link(conn, industry_ids[row["c"]], "PART_OF", industry_ids[row["up"]])
            for layer in industry_layers[row["c"]]:
                if layer in layer_ids:
                    _link(conn, industry_ids[row["c"]], "BELONGS_TO", layer_ids[layer])

        capability_ids: dict[str, str] = {}
        for row in seed["capabilities"]:
            entity_id = ontology._upsert_entity(conn, "Capability", row["n"], row["p"])
            capability_ids[row["id"]] = entity_id
            _set_code(conn, "capability", row["id"], entity_id)
        for row in seed["capabilities"]:
            if row.get("up"):
                _link(conn, capability_ids[row["id"]], "PART_OF", capability_ids[row["up"]])
            for layer in row.get("d", []):
                if layer in layer_ids:
                    _link(conn, capability_ids[row["id"]], "BELONGS_TO", layer_ids[layer])
        capability_names = {row["id"]: row["n"] for row in seed["capabilities"]}
        leaf_capabilities = [row for row in seed["capabilities"] if row.get("k")]

        health_ids: dict[str, str] = {}
        if "capability_domains" in tables:
            health_columns = [
                row["name"] for row in conn.execute("PRAGMA table_info(capability_domains)").fetchall()
            ]
            if len(health_columns) >= 3:
                for row in conn.execute("SELECT * FROM capability_domains").fetchall():
                    code, name, purpose = (str(row[index] or "") for index in range(3))
                    if not code or not name:
                        continue
                    entity_id = ontology._upsert_entity(conn, "Capability", name, purpose[:500])
                    health_ids[code] = entity_id
                    _set_code(conn, "health_capability", code, entity_id)

        # Rule-derived links are rebuilt from scratch so that a changed seed
        # never leaves stale capability or industry links behind.
        conn.execute(
            """DELETE FROM resource_ontology_relations
               WHERE predicate IN ('HAS_CAPABILITY', 'SERVES')
                 AND subject_id IN (
                     SELECT entity_id FROM resource_catalog_sources
                     UNION SELECT entity_id FROM ontology_codes WHERE scheme = 'builtin_tool')
                 AND object_id IN (
                     SELECT entity_id FROM ontology_codes
                     WHERE scheme IN ('capability', 'industry', 'health_capability'))"""
        )

        mapped = 0
        linked_resources = 0
        if has_catalog and {"resource_id", "resource_name"}.issubset(columns):
            optional = {
                name: f"COALESCE(r.{name}, '')" if name in columns else "''"
                for name in (
                    "module_code",
                    "module_name",
                    "asset_category",
                    "function_description",
                    "tech_stack",
                    "original_license",
                    "access_method",
                    "source_url",
                )
            }
            rows = conn.execute(
                f"""SELECT s.entity_id, r.resource_id, r.resource_name,
                           {', '.join(f'{expr} AS {name}' for name, expr in optional.items())}
                    FROM resource_catalog_sources s
                    JOIN resources r ON r.resource_id = s.resource_id"""
            ).fetchall()
            health_map: dict[str, set[str]] = {}
            if "resource_capability_map" in tables:
                for row in conn.execute(
                    "SELECT resource_id, capability_id FROM resource_capability_map"
                ).fetchall():
                    health_map.setdefault(row["resource_id"], set()).add(row["capability_id"])
            capabilities_by_entity: dict[str, list[str]] = {}
            for row in rows:
                entity_id = row["entity_id"]
                linked_resources += 1
                module_code = row["module_code"]
                if module_code in module_ids:
                    _link(conn, entity_id, "BELONGS_TO", module_ids[module_code])
                for code in module_industries.get(module_code, []):
                    _link(conn, entity_id, "SERVES", industry_ids[code])
                own_text = " ".join(
                    (
                        row["resource_name"],
                        row["asset_category"],
                        row["function_description"],
                        row["tech_stack"],
                    )
                )
                # The module name is only a fallback: it describes the shelf a
                # resource sits on, not what the resource itself does.
                ranked = score_capabilities(own_text, leaf_capabilities)[
                    :MAX_CAPABILITIES_PER_RESOURCE
                ] or score_capabilities(row["module_name"], leaf_capabilities)[:2]
                matched = [capability_id for capability_id, _hits in ranked]
                for capability_id in matched:
                    _link(conn, entity_id, "HAS_CAPABILITY", capability_ids[capability_id])
                for code in health_map.get(row["resource_id"], ()):
                    if code in health_ids:
                        _link(conn, entity_id, "HAS_CAPABILITY", health_ids[code])
                merged = capabilities_by_entity.setdefault(entity_id, [])
                for capability_id in matched:
                    if capability_names[capability_id] not in merged:
                        merged.append(capability_names[capability_id])
                license_name = row["original_license"].strip()
                conn.execute(
                    """UPDATE open_resource_registry SET
                           license = CASE WHEN license IN ('', 'unknown') AND ? != ''
                                          THEN ? ELSE license END,
                           access_method = CASE WHEN access_method = '' THEN ? ELSE access_method END,
                           github_url = CASE WHEN github_url = '' THEN ? ELSE github_url END
                       WHERE resource_id = ?""",
                    (
                        license_name,
                        license_name,
                        row["access_method"].strip(),
                        _github_url(row["source_url"]),
                        entity_id,
                    ),
                )
            for entity_id, names in capabilities_by_entity.items():
                if names:
                    mapped += 1
                conn.execute(
                    "UPDATE open_resource_registry SET capabilities_json = ? WHERE resource_id = ?",
                    (json.dumps(names, ensure_ascii=False), entity_id),
                )
            distinct_resources = len(capabilities_by_entity)
        else:
            distinct_resources = 0

        now = _now()
        conn.execute("DELETE FROM ontology_codes WHERE scheme = 'builtin_tool'")
        for row in seed["builtin_tools"]:
            entity_id = ontology._upsert_entity(
                conn, "Tool", f"{row['tool']}（BioArk 内置工具）", row["p"]
            )
            _set_code(conn, "builtin_tool", f"{row['server']}/{row['tool']}", entity_id)
            for capability_id in row.get("cap", []):
                _link(conn, entity_id, "HAS_CAPABILITY", capability_ids[capability_id])
            conn.execute(
                """INSERT INTO open_resource_registry
                   (resource_id, provider, official_url, domains_json, capabilities_json,
                    access_method, authentication, pricing_model, free_tier, license,
                    mcp_available, execution_method, maintenance_status, security_risk,
                    confidence, validation_status, created_at, updated_at)
                   VALUES (?, 'BioArk', '', '[]', ?, ?, 'none', 'free_public', 'no key required',
                           'project', 1, 'mcp_stdio', 'active', 'read-only public HTTPS requests',
                           1, 'candidate_unverified', ?, ?)
                   ON CONFLICT(resource_id) DO UPDATE SET
                       capabilities_json = excluded.capabilities_json,
                       access_method = excluded.access_method,
                       updated_at = excluded.updated_at""",
                (
                    entity_id,
                    json.dumps(
                        [capability_names[item] for item in row.get("cap", [])], ensure_ascii=False
                    ),
                    f"mcp_tool:{row['server']}/{row['tool']}",
                    now,
                    now,
                ),
            )

        stats = {
            "builtin_tools": len(seed["builtin_tools"]),
            "layers": len(layer_ids),
            "modules": len(module_ids),
            "industries": len(industry_ids),
            "industry_sections": sum(1 for row in seed["industries"] if not row.get("up")),
            "capabilities": len(capability_ids),
            "health_capability_domains": len(health_ids),
            "catalog_rows_linked": linked_resources,
            "catalog_resources": distinct_resources,
            "catalog_resources_with_capability": mapped,
            "capability_coverage_pct": round(mapped / distinct_resources * 100, 1)
            if distinct_resources
            else None,
            "applied_at": _now(),
        }
        conn.execute(
            """INSERT INTO ontology_seed_state(name, fingerprint, applied_at, stats_json)
               VALUES ('base', ?, ?, ?)
               ON CONFLICT(name) DO UPDATE SET fingerprint = excluded.fingerprint,
                   applied_at = excluded.applied_at, stats_json = excluded.stats_json""",
            (fingerprint, stats["applied_at"], json.dumps(stats, ensure_ascii=False)),
        )
    refresh_builtin_tool_status()
    return {**stats, "skipped": False}


def refresh_builtin_tool_status() -> dict[str, int]:
    """Mark a built-in tool callable only when the execution trace recorded a success.

    The status is evidence-based: a tool that has never run successfully through
    the gateway stays ``candidate_unverified`` even though its code exists.
    """
    with connect() as conn:
        if not _table_exists(conn, "ontology_codes"):
            return {"verified": 0, "unverified": 0}
        tools = conn.execute(
            "SELECT code, entity_id FROM ontology_codes WHERE scheme = 'builtin_tool'"
        ).fetchall()
        has_trace = _table_exists(conn, "execution_events")
        verified = 0
        for row in tools:
            server_id, _, tool_name = row["code"].partition("/")
            success = (
                conn.execute(
                    """SELECT MAX(COALESCE(finished_at, started_at)) AS at, COUNT(*) AS n
                       FROM execution_events
                       WHERE event_type = 'tool_call' AND status = 'success'
                         AND server_id = ? AND tool_name = ?""",
                    (server_id, tool_name),
                ).fetchone()
                if has_trace
                else None
            )
            if success is not None and success["n"]:
                verified += 1
                evidence = [
                    {
                        "url": "",
                        "claim": f"{success['n']} successful gateway executions recorded in execution_events",
                        "method": "mcp_tool_call",
                        "result": "passed",
                        "verified_at": success["at"],
                    }
                ]
                conn.execute(
                    """UPDATE open_resource_registry SET validation_status = 'verified_callable',
                           last_verified_at = ?, verification_evidence_json = ?
                       WHERE resource_id = ?""",
                    (success["at"], json.dumps(evidence, ensure_ascii=False), row["entity_id"]),
                )
            else:
                conn.execute(
                    """UPDATE open_resource_registry SET validation_status = 'candidate_unverified',
                           last_verified_at = NULL, verification_evidence_json = '[]'
                       WHERE resource_id = ?""",
                    (row["entity_id"],),
                )
    return {"verified": verified, "unverified": len(tools) - verified}


def _descendants(conn, entity_id: str) -> list[str]:
    rows = conn.execute(
        """WITH RECURSIVE tree(entity_id) AS (
               SELECT ?
               UNION
               SELECT r.subject_id FROM resource_ontology_relations r
               JOIN tree ON r.object_id = tree.entity_id
               WHERE r.predicate = 'PART_OF')
           SELECT entity_id FROM tree""",
        (entity_id,),
    ).fetchall()
    return [row["entity_id"] for row in rows]


def _table_exists(conn, name: str) -> bool:
    return bool(
        conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
        ).fetchone()
    )


def _resource_rows(conn, entity_ids: list[str], predicate: str, limit: int) -> list[dict[str, Any]]:
    if not entity_ids:
        return []
    signals = _table_exists(conn, "resource_signals")
    placeholders = ",".join("?" * len(entity_ids))
    rows = conn.execute(
        f"""SELECT DISTINCT e.entity_id, e.entity_type, e.name, e.purpose,
                   r.official_url, r.github_url, r.license, r.access_method,
                   r.validation_status, r.maintenance_status,
                   {'g.stars, g.pushed_at' if signals else 'NULL AS stars, NULL AS pushed_at'}
            FROM resource_ontology_relations rel
            JOIN resource_ontology_entities e ON e.entity_id = rel.subject_id
            LEFT JOIN open_resource_registry r ON r.resource_id = e.entity_id
            {'LEFT JOIN resource_signals g ON g.entity_id = e.entity_id' if signals else ''}
            WHERE rel.predicate = ? AND rel.object_id IN ({placeholders})
              AND e.entity_type NOT IN ('Domain', 'Capability', 'Industry')
            ORDER BY (COALESCE(r.validation_status, '') = 'verified_callable') DESC,
                     (COALESCE(r.maintenance_status, '') IN ('archived', 'stale', 'missing')),
                     COALESCE({'g.stars' if signals else 'NULL'}, -1) DESC, e.name
            LIMIT ?""",
        (predicate, *entity_ids, limit),
    ).fetchall()
    return [dict(row) for row in rows]


def _limit(value: Any, maximum: int = 100) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= maximum:
        raise ValueError(f"limit must be an integer between 1 and {maximum}")
    return value


def list_capabilities() -> dict[str, Any]:
    """The controlled capability vocabulary with resource counts per node."""
    sync_base()
    with connect() as conn:
        rows = conn.execute(
            """SELECT c.code, e.entity_id, e.name, e.purpose,
                      (SELECT pc.code FROM resource_ontology_relations rel
                       JOIN ontology_codes pc ON pc.entity_id = rel.object_id AND pc.scheme = 'capability'
                       WHERE rel.subject_id = e.entity_id AND rel.predicate = 'PART_OF') AS parent,
                      (SELECT COUNT(*) FROM resource_ontology_relations rel
                       WHERE rel.object_id = e.entity_id AND rel.predicate = 'HAS_CAPABILITY') AS resources
               FROM ontology_codes c
               JOIN resource_ontology_entities e ON e.entity_id = c.entity_id
               WHERE c.scheme = 'capability' ORDER BY c.code"""
        ).fetchall()
    return {
        "count": len(rows),
        "capabilities": [
            {
                "id": row["code"],
                "name": row["name"],
                "purpose": row["purpose"],
                "parent": row["parent"],
                "resource_count": row["resources"],
            }
            for row in rows
        ],
    }


def resources_for_capability(capability: str, limit: int = 20) -> dict[str, Any]:
    """Resources that provide a capability (by id or exact name), including sub-capabilities."""
    limit = _limit(limit)
    if not isinstance(capability, str) or not capability.strip() or len(capability) > 120:
        raise ValueError("capability must be a capability id or name")
    sync_base()
    key = capability.strip()
    with connect() as conn:
        row = conn.execute(
            """SELECT c.code, e.entity_id, e.name, e.purpose FROM ontology_codes c
               JOIN resource_ontology_entities e ON e.entity_id = c.entity_id
               WHERE c.scheme IN ('capability', 'health_capability')
                 AND (c.code = ? OR e.canonical_name = ?)""",
            (key, key.casefold()),
        ).fetchone()
        if row is None:
            return {"capability": key, "found": False, "count": 0, "resources": []}
        resources = _resource_rows(conn, _descendants(conn, row["entity_id"]), "HAS_CAPABILITY", limit)
    return {
        "capability": {"id": row["code"], "name": row["name"], "purpose": row["purpose"]},
        "found": True,
        "count": len(resources),
        "resources": resources,
        "note": "Catalogue membership does not mean a resource is installed or callable.",
    }


def resources_for_industry(industry: str, limit: int = 20) -> dict[str, Any]:
    """Resources that serve an industry (GB/T 4754 code such as 27, C or 271), including sub-industries."""
    limit = _limit(limit)
    if not isinstance(industry, str) or not industry.strip() or len(industry) > 120:
        raise ValueError("industry must be a GB/T 4754 code or an industry name")
    sync_base()
    key = industry.strip()
    with connect() as conn:
        row = conn.execute(
            """SELECT c.code, e.entity_id, e.name, e.purpose FROM ontology_codes c
               JOIN resource_ontology_entities e ON e.entity_id = c.entity_id
               WHERE c.scheme = 'industry'
                 AND (c.code = ? OR e.canonical_name = ? OR e.name LIKE ?)
               ORDER BY (c.code = ?) DESC, LENGTH(c.code) LIMIT 1""",
            (key.upper(), key.casefold(), f"% {key}", key.upper()),
        ).fetchone()
        if row is None:
            return {"industry": key, "found": False, "count": 0, "resources": []}
        resources = _resource_rows(conn, _descendants(conn, row["entity_id"]), "SERVES", limit)
    return {
        "industry": {"code": row["code"], "name": row["name"], "purpose": row["purpose"]},
        "found": True,
        "count": len(resources),
        "resources": resources,
        "note": "Catalogue membership does not mean a resource is installed or callable.",
    }


def find_resources_for_task(task: str, limit: int = 12) -> dict[str, Any]:
    """Map a free-text task to capabilities by keyword, then list their resources."""
    limit = _limit(limit, 50)
    if not isinstance(task, str) or not task.strip() or len(task) > 1000:
        raise ValueError("task must contain 1-1000 characters")
    seed = load_seed()
    leaves = [row for row in seed["capabilities"] if row.get("k")]
    with_names = [{**row, "k": [*row["k"], *row.get("q", []), row["n"]]} for row in leaves]
    ranked = score_capabilities(task, with_names)[:4]
    names = {row["id"]: row["n"] for row in leaves}
    matches = []
    for capability_id, hits in ranked:
        found = resources_for_capability(capability_id, limit)
        matches.append(
            {
                "capability_id": capability_id,
                "capability": names[capability_id],
                "keyword_hits": hits,
                "resources": found["resources"][: max(2, limit // max(1, len(ranked)))],
            }
        )
    return {
        "task": task.strip(),
        "matched_capabilities": matches,
        "gap": not any(match["resources"] for match in matches),
        "note": (
            "Matching is by keyword against the controlled capability vocabulary. "
            "An empty result is a capability gap, not proof that no resource exists."
        ),
    }


def overview() -> dict[str, Any]:
    """Counts that describe the current ontology."""
    stats = sync_base()
    with connect() as conn:
        entity_counts = {
            row["entity_type"]: row["n"]
            for row in conn.execute(
                "SELECT entity_type, COUNT(*) AS n FROM resource_ontology_entities GROUP BY 1"
            ).fetchall()
        }
        relation_counts = {
            row["predicate"]: row["n"]
            for row in conn.execute(
                "SELECT predicate, COUNT(*) AS n FROM resource_ontology_relations GROUP BY 1"
            ).fetchall()
        }
        status_counts = {
            row["validation_status"]: row["n"]
            for row in conn.execute(
                "SELECT validation_status, COUNT(*) AS n FROM open_resource_registry GROUP BY 1"
            ).fetchall()
        }
        maintenance_counts = {
            row["maintenance_status"]: row["n"]
            for row in conn.execute(
                "SELECT maintenance_status, COUNT(*) AS n FROM open_resource_registry GROUP BY 1"
            ).fetchall()
        }
    resource_types = {"Domain", "Capability", "Industry", "Dependency", "License", "Evidence", "Provider"}
    return {
        "resources": sum(n for kind, n in entity_counts.items() if kind not in resource_types),
        "entities_by_type": entity_counts,
        "relations_by_predicate": relation_counts,
        "validation_status": status_counts,
        "maintenance_status": maintenance_counts,
        "base": {key: value for key, value in stats.items() if key != "skipped"},
    }
