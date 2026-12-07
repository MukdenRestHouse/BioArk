"""Name-and-purpose ontology plus a separate evidence-rich open-resource registry."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from resource_registry.db import connect


ENTITY_TYPES = {
    "Resource",
    "Tool",
    "Skill",
    "API",
    "MCPServer",
    "Dataset",
    "Model",
    "Workflow",
    "Package",
    "Repository",
    "Domain",
    "Capability",
    "Industry",
    "Dependency",
    "License",
    "Evidence",
    "Provider",
}
RELATIONS = {
    "PROVIDES",
    "CONTAINS",
    "IMPLEMENTS",
    "EXPOSES",
    "BELONGS_TO",
    "HAS_CAPABILITY",
    "USES",
    "REQUIRES",
    "DEPENDS_ON",
    "COMPATIBLE_WITH",
    "LICENSED_UNDER",
    "REPLACES",
    "ALTERNATIVE_TO",
    "EVALUATED_BY",
    "PART_OF",
    "SERVES",
}
VALIDATION_STATUSES = {
    "verified_callable",
    "verified_installable",
    "needs_adapter",
    "guidance_only",
    "data_only",
    "unavailable",
    "candidate_unverified",
}
RESOURCE_ENTRY_TYPES = {
    "Resource",
    "Tool",
    "Skill",
    "API",
    "MCPServer",
    "Dataset",
    "Model",
    "Workflow",
    "Package",
    "Repository",
}
PRICING_MODELS = {
    "free_public",
    "free_registration",
    "free_limited",
    "open_source_local",
    "open_source_paid_service",
    "commercial",
    "unknown",
}
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS resource_ontology_entities (
    entity_id TEXT PRIMARY KEY,
    entity_type TEXT NOT NULL,
    name TEXT NOT NULL,
    purpose TEXT NOT NULL,
    canonical_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(entity_type, canonical_name)
);
CREATE TABLE IF NOT EXISTS resource_ontology_relations (
    relation_id TEXT PRIMARY KEY,
    subject_id TEXT NOT NULL REFERENCES resource_ontology_entities(entity_id),
    predicate TEXT NOT NULL,
    object_id TEXT NOT NULL REFERENCES resource_ontology_entities(entity_id),
    created_at TEXT NOT NULL,
    UNIQUE(subject_id, predicate, object_id)
);
CREATE TABLE IF NOT EXISTS open_resource_registry (
    resource_id TEXT PRIMARY KEY REFERENCES resource_ontology_entities(entity_id),
    provider TEXT NOT NULL DEFAULT 'unknown',
    official_url TEXT NOT NULL DEFAULT '',
    github_url TEXT NOT NULL DEFAULT '',
    domains_json TEXT NOT NULL DEFAULT '[]',
    capabilities_json TEXT NOT NULL DEFAULT '[]',
    input_schema_json TEXT NOT NULL DEFAULT '{}',
    output_schema_json TEXT NOT NULL DEFAULT '{}',
    access_method TEXT NOT NULL DEFAULT '',
    authentication TEXT NOT NULL DEFAULT 'unknown',
    pricing_model TEXT NOT NULL DEFAULT 'unknown',
    free_tier TEXT NOT NULL DEFAULT 'unknown',
    license TEXT NOT NULL DEFAULT 'unknown',
    dependencies_json TEXT NOT NULL DEFAULT '[]',
    installation_method TEXT NOT NULL DEFAULT '',
    api_documentation TEXT NOT NULL DEFAULT '',
    mcp_available INTEGER NOT NULL DEFAULT 0,
    mcp_required INTEGER NOT NULL DEFAULT 0,
    execution_method TEXT NOT NULL DEFAULT '',
    maintenance_status TEXT NOT NULL DEFAULT 'unknown',
    last_verified_at TEXT,
    verification_evidence_json TEXT NOT NULL DEFAULT '[]',
    security_risk TEXT NOT NULL DEFAULT 'unknown',
    confidence REAL NOT NULL DEFAULT 0,
    validation_status TEXT NOT NULL DEFAULT 'candidate_unverified',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_open_resource_status
    ON open_resource_registry(validation_status, updated_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS idx_open_resource_official_url
    ON open_resource_registry(official_url) WHERE official_url != '';
CREATE TABLE IF NOT EXISTS resource_catalog_sources (
    resource_id TEXT PRIMARY KEY,
    entity_id TEXT NOT NULL REFERENCES resource_ontology_entities(entity_id),
    source_url TEXT NOT NULL DEFAULT '',
    domains_json TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS resource_ontology_fts USING fts5(
    name,
    purpose,
    content='resource_ontology_entities',
    content_rowid='rowid',
    tokenize='unicode61'
);
CREATE TRIGGER IF NOT EXISTS resource_ontology_fts_insert
AFTER INSERT ON resource_ontology_entities BEGIN
    INSERT INTO resource_ontology_fts(rowid, name, purpose)
    VALUES (new.rowid, new.name, new.purpose);
END;
CREATE TRIGGER IF NOT EXISTS resource_ontology_fts_delete
AFTER DELETE ON resource_ontology_entities BEGIN
    INSERT INTO resource_ontology_fts(resource_ontology_fts, rowid, name, purpose)
    VALUES ('delete', old.rowid, old.name, old.purpose);
END;
CREATE TRIGGER IF NOT EXISTS resource_ontology_fts_update
AFTER UPDATE OF name, purpose ON resource_ontology_entities BEGIN
    INSERT INTO resource_ontology_fts(resource_ontology_fts, rowid, name, purpose)
    VALUES ('delete', old.rowid, old.name, old.purpose);
    INSERT INTO resource_ontology_fts(rowid, name, purpose)
    VALUES (new.rowid, new.name, new.purpose);
END;
CREATE TABLE IF NOT EXISTS ontology_schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def initialize() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA_SQL)
        if not conn.execute(
            "SELECT 1 FROM ontology_schema_migrations WHERE version = 1"
        ).fetchone():
            conn.execute("INSERT INTO resource_ontology_fts(resource_ontology_fts) VALUES ('rebuild')")
            conn.execute(
                "INSERT INTO ontology_schema_migrations(version, applied_at) VALUES (1, ?)",
                (_now(),),
            )
        columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(open_resource_registry)").fetchall()
        }
        if "provider" not in columns:
            conn.execute(
                "ALTER TABLE open_resource_registry ADD COLUMN provider TEXT NOT NULL DEFAULT 'unknown'"
            )


def sync_existing_resource_catalog() -> int:
    """Idempotently migrate legacy catalogue rows without implying callability."""
    initialize()
    inserted = 0
    with connect() as conn:
        columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(resources)").fetchall()
        }
        if not {"resource_id", "resource_name"}.issubset(columns):
            return 0
        source_fields = (
            "function_description",
            "asset_category",
            "domain_name",
            "source_url",
        )
        optional = {
            name: f"COALESCE({name}, '')" if name in columns else "''"
            for name in source_fields
        }
        rows = conn.execute(
            f"""SELECT resource_id, resource_name, {optional['function_description']} AS purpose,
                       {optional['asset_category']} AS asset_category,
                       {optional['domain_name']} AS domain_name,
                       {optional['source_url']} AS source_url
                FROM resources"""
        ).fetchall()
        url_counts: dict[str, int] = {}
        normalized_urls: dict[str, str] = {}
        for row in rows:
            normalized = _normalize_catalog_url(row["source_url"])
            if normalized:
                url_counts[normalized] = url_counts.get(normalized, 0) + 1
                normalized_urls[str(row["resource_id"])] = normalized
        now = _now()
        for row in rows:
            name = str(row["resource_name"] or "").strip()
            if not name:
                continue
            purpose = str(row["purpose"] or row["asset_category"] or "").strip()
            entity_id = _upsert_entity(conn, "Resource", name, purpose)
            domain = str(row["domain_name"] or "").strip()
            if domain:
                domain_id = _upsert_entity(conn, "Domain", domain, "")
                _link(conn, entity_id, "BELONGS_TO", domain_id)
            source_url = normalized_urls.get(str(row["resource_id"]), "")
            official_url = source_url if url_counts.get(source_url) == 1 else ""
            provider = (urlsplit(source_url).hostname or "").casefold() if source_url else "unknown"
            conn.execute(
                """INSERT INTO resource_catalog_sources
                   (resource_id, entity_id, source_url, domains_json, updated_at)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(resource_id) DO UPDATE SET
                       entity_id = excluded.entity_id,
                       source_url = excluded.source_url,
                       domains_json = excluded.domains_json,
                       updated_at = excluded.updated_at""",
                (
                    str(row["resource_id"]),
                    entity_id,
                    source_url,
                    json.dumps([domain] if domain else [], ensure_ascii=False),
                    now,
                ),
            )
            try:
                conn.execute(
                    """INSERT OR IGNORE INTO open_resource_registry
                       (resource_id, provider, official_url, domains_json, capabilities_json,
                        access_method, authentication, pricing_model, free_tier, license,
                        maintenance_status, security_risk, confidence, validation_status,
                        created_at, updated_at)
                       VALUES (?, ?, ?, ?, '[]', ?, 'unknown', 'unknown', 'unknown', 'unknown',
                               'unknown', 'unknown', 0, 'candidate_unverified', ?, ?)""",
                    (
                        entity_id,
                        provider or "unknown",
                        official_url,
                        json.dumps([domain] if domain else [], ensure_ascii=False),
                        "",
                        now,
                        now,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                if "UNIQUE constraint failed: open_resource_registry.official_url" not in str(exc):
                    raise
                conn.execute(
                    """INSERT OR IGNORE INTO open_resource_registry
                       (resource_id, provider, official_url, domains_json, capabilities_json,
                        access_method, authentication, pricing_model, free_tier, license,
                        maintenance_status, security_risk, confidence, validation_status,
                        created_at, updated_at)
                       VALUES (?, ?, '', ?, '[]', '', 'unknown', 'unknown', 'unknown', 'unknown',
                               'unknown', 'unknown', 0, 'candidate_unverified', ?, ?)""",
                    (
                        entity_id,
                        provider or "unknown",
                        json.dumps([domain] if domain else [], ensure_ascii=False),
                        now,
                        now,
                    ),
                )
            inserted += 1
    return inserted


def _normalize_catalog_url(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        return ""
    candidate = value.strip()
    if candidate in {"—", "-", "–", "N/A", "n/a"}:
        return ""
    if "://" not in candidate:
        candidate = "https://" + candidate
    try:
        return _public_https_url(candidate, "catalog source_url")
    except ValueError:
        return ""


def _public_https_url(value: Any, label: str) -> str:
    if value in (None, ""):
        return ""
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError(f"{label} must be a public HTTPS URL no longer than 2048 characters")
    parsed = urlsplit(value.strip())
    hostname = parsed.hostname
    if (
        parsed.scheme != "https"
        or not hostname
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
        or hostname.casefold() == "localhost"
        or hostname.casefold().endswith(".localhost")
    ):
        raise ValueError(f"{label} must be a public HTTPS URL without embedded credentials")
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        return value.strip()
    if not address.is_global:
        raise ValueError(f"{label} cannot use a private or reserved IP address")
    raise ValueError(f"{label} must use a public hostname instead of an IP literal")


def _string(value: Any, label: str, maximum: int, default: str = "") -> str:
    if value is None:
        value = default
    if not isinstance(value, str) or len(value) > maximum:
        raise ValueError(f"{label} must be a string no longer than {maximum} characters")
    return value.strip()


def _string_list(value: Any, label: str, maximum_items: int = 30) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > maximum_items:
        raise ValueError(f"{label} must be an array of at most {maximum_items} strings")
    values = []
    for item in value:
        if not isinstance(item, str) or not item.strip() or len(item) > 240:
            raise ValueError(f"Every {label} item must be a non-empty string of at most 240 characters")
        if item.strip() not in values:
            values.append(item.strip())
    return values


def _json_value(value: Any, label: str, expected: type) -> str:
    if value is None:
        value = expected()
    if not isinstance(value, expected):
        raise ValueError(f"{label} must be a JSON {expected.__name__}")
    try:
        return json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must contain JSON-compatible values") from exc


def _entity_id(entity_type: str, name: str) -> tuple[str, str]:
    canonical = name.casefold().strip()
    return hashlib.sha256(f"{entity_type.casefold()}:{canonical}".encode("utf-8")).hexdigest(), canonical


def _upsert_entity(conn, entity_type: str, name: str, purpose: str) -> str:
    if entity_type not in ENTITY_TYPES:
        raise ValueError(f"Unsupported ontology entity type: {entity_type}")
    entity_id, canonical = _entity_id(entity_type, name)
    now = _now()
    conn.execute(
        """INSERT INTO resource_ontology_entities
           (entity_id, entity_type, name, purpose, canonical_name, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(entity_type, canonical_name) DO UPDATE SET
               purpose = CASE WHEN excluded.purpose != ''
                              THEN excluded.purpose
                              ELSE resource_ontology_entities.purpose END,
               updated_at = excluded.updated_at""",
        (entity_id, entity_type, name.strip(), purpose.strip(), canonical, now, now),
    )
    row = conn.execute(
        """SELECT entity_id FROM resource_ontology_entities
           WHERE entity_type = ? AND canonical_name = ?""",
        (entity_type, canonical),
    ).fetchone()
    return row["entity_id"]


def _link(conn, subject_id: str, predicate: str, object_id: str) -> None:
    if predicate not in RELATIONS:
        raise ValueError(f"Unsupported ontology relationship: {predicate}")
    for entity_id in (subject_id, object_id):
        if not conn.execute(
            "SELECT 1 FROM resource_ontology_entities WHERE entity_id = ?", (entity_id,)
        ).fetchone():
            raise ValueError(f"Unknown ontology entity: {entity_id}")
    conn.execute(
        """INSERT OR IGNORE INTO resource_ontology_relations
           (relation_id, subject_id, predicate, object_id, created_at)
           VALUES (?, ?, ?, ?, ?)""",
        (str(uuid.uuid4()), subject_id, predicate, object_id, _now()),
    )


def register_resource(payload: dict[str, Any]) -> dict[str, Any]:
    """Persist a resource ontology node (name/purpose) and its separate registry metadata."""
    if not isinstance(payload, dict):
        raise ValueError("Resource registration payload must be an object")
    name = _string(payload.get("resource_name"), "resource_name", 240)
    purpose = _string(payload.get("purpose"), "purpose", 2000)
    entity_type = _string(payload.get("resource_type"), "resource_type", 40)
    if not name or not purpose:
        raise ValueError("resource_name and purpose are required")
    if entity_type not in ENTITY_TYPES - {
        "Domain", "Capability", "Industry", "Dependency", "License", "Evidence", "Provider"
    }:
        raise ValueError(f"Unsupported resource_type: {entity_type}")

    official_url = _public_https_url(payload.get("official_url"), "official_url")
    if not official_url:
        raise ValueError("official_url is required for resource registration")
    provider = _string(payload.get("provider"), "provider", 240, "unknown")
    github_url = _public_https_url(payload.get("github_url"), "github_url")
    domains = _string_list(payload.get("domains"), "domains")
    capabilities = _string_list(payload.get("capabilities"), "capabilities")
    dependencies = _string_list(payload.get("dependencies"), "dependencies")
    evidence = payload.get("verification_evidence", [])
    if not isinstance(evidence, list) or len(evidence) > 20:
        raise ValueError("verification_evidence must be an array of at most 20 records")
    normalized_evidence = []
    for item in evidence:
        if not isinstance(item, dict):
            raise ValueError("Each verification_evidence record must be an object")
        url = _public_https_url(item.get("url"), "verification evidence url")
        claim = _string(item.get("claim"), "verification evidence claim", 1000)
        method = _string(item.get("method"), "verification evidence method", 80)
        result = _string(item.get("result"), "verification evidence result", 40)
        if not claim or not method or not url:
            raise ValueError("Evidence requires a public URL, claim, and method")
        normalized_evidence.append(
            {
                "url": url,
                "claim": claim,
                "method": method,
                "result": result or "observed",
                "verified_at": _string(item.get("verified_at"), "verified_at", 80, _now()),
            }
        )

    status = _string(
        payload.get("validation_status"), "validation_status", 40, "candidate_unverified"
    )
    if status not in VALIDATION_STATUSES:
        raise ValueError(f"Unsupported validation_status: {status}")
    if status == "verified_callable" and not any(
        item["method"] in {"runtime_api_call", "mcp_tool_call"} and item["result"] == "passed"
        for item in normalized_evidence
    ):
        raise ValueError("verified_callable requires a passed runtime_api_call or mcp_tool_call evidence record")
    if status == "verified_installable" and not any(
        item["method"] == "installation_test" and item["result"] == "passed"
        for item in normalized_evidence
    ):
        raise ValueError("verified_installable requires a passed installation_test evidence record")

    pricing = _string(payload.get("pricing_model"), "pricing_model", 40, "unknown")
    if pricing not in PRICING_MODELS:
        raise ValueError(f"Unsupported pricing_model: {pricing}")
    authentication = _string(payload.get("authentication"), "authentication", 80, "unknown")
    free_tier = _string(payload.get("free_tier"), "free_tier", 500, "unknown")
    license_name = _string(payload.get("license"), "license", 300, "unknown")
    access_method = _string(payload.get("access_method"), "access_method", 500)
    installation_method = _string(payload.get("installation_method"), "installation_method", 1000)
    api_documentation = _public_https_url(payload.get("api_documentation"), "api_documentation")
    execution_method = _string(payload.get("execution_method"), "execution_method", 200)
    maintenance = _string(payload.get("maintenance_status"), "maintenance_status", 80, "unknown")
    security_risk = _string(payload.get("security_risk"), "security_risk", 1000, "unknown")
    confidence = payload.get("confidence", 0)
    if not isinstance(confidence, (int, float)) or isinstance(confidence, bool) or not 0 <= confidence <= 1:
        raise ValueError("confidence must be a number between 0 and 1")
    input_schema = _json_value(payload.get("input_schema"), "input_schema", dict)
    output_schema = _json_value(payload.get("output_schema"), "output_schema", dict)
    mcp_available = payload.get("mcp_available", False)
    mcp_required = payload.get("mcp_required", False)
    if not isinstance(mcp_available, bool) or not isinstance(mcp_required, bool):
        raise ValueError("mcp_available and mcp_required must be booleans")

    initialize()
    now = _now()
    with connect() as conn:
        entity_id = _upsert_entity(conn, entity_type, name, purpose)
        for domain in domains:
            domain_id = _upsert_entity(conn, "Domain", domain, "")
            _link(conn, entity_id, "BELONGS_TO", domain_id)
        for capability in capabilities:
            capability_id = _upsert_entity(conn, "Capability", capability, "")
            _link(conn, entity_id, "HAS_CAPABILITY", capability_id)
        for dependency in dependencies:
            dependency_id = _upsert_entity(conn, "Dependency", dependency, "")
            _link(conn, entity_id, "DEPENDS_ON", dependency_id)
        if provider.casefold() not in {"", "unknown", "不明", "未知"}:
            provider_id = _upsert_entity(conn, "Provider", provider, "")
            _link(conn, provider_id, "PROVIDES", entity_id)
        if license_name.casefold() not in {"", "unknown", "不明", "未知"}:
            license_id = _upsert_entity(conn, "License", license_name, "")
            _link(conn, entity_id, "LICENSED_UNDER", license_id)
        for item in normalized_evidence:
            evidence_id = _upsert_entity(conn, "Evidence", item["url"], item["claim"])
            _link(conn, entity_id, "EVALUATED_BY", evidence_id)
        try:
            conn.execute(
                """INSERT INTO open_resource_registry
                   (resource_id, provider, official_url, github_url, domains_json, capabilities_json,
                    input_schema_json, output_schema_json, access_method, authentication,
                    pricing_model, free_tier, license, dependencies_json, installation_method,
                    api_documentation, mcp_available, mcp_required, execution_method,
                    maintenance_status, last_verified_at, verification_evidence_json,
                    security_risk, confidence, validation_status, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(resource_id) DO UPDATE SET
                     provider=excluded.provider, official_url=excluded.official_url,
                     github_url=excluded.github_url,
                     domains_json=excluded.domains_json, capabilities_json=excluded.capabilities_json,
                     input_schema_json=excluded.input_schema_json, output_schema_json=excluded.output_schema_json,
                     access_method=excluded.access_method, authentication=excluded.authentication,
                     pricing_model=excluded.pricing_model, free_tier=excluded.free_tier,
                     license=excluded.license, dependencies_json=excluded.dependencies_json,
                     installation_method=excluded.installation_method, api_documentation=excluded.api_documentation,
                     mcp_available=excluded.mcp_available, mcp_required=excluded.mcp_required,
                     execution_method=excluded.execution_method, maintenance_status=excluded.maintenance_status,
                     last_verified_at=excluded.last_verified_at,
                     verification_evidence_json=excluded.verification_evidence_json,
                     security_risk=excluded.security_risk, confidence=excluded.confidence,
                     validation_status=excluded.validation_status, updated_at=excluded.updated_at""",
                (
                    entity_id,
                    provider,
                    official_url,
                    github_url,
                    json.dumps(domains, ensure_ascii=False),
                    json.dumps(capabilities, ensure_ascii=False),
                    input_schema,
                    output_schema,
                    access_method,
                    authentication,
                    pricing,
                    free_tier,
                    license_name,
                    json.dumps(dependencies, ensure_ascii=False),
                    installation_method,
                    api_documentation,
                    int(mcp_available),
                    int(mcp_required),
                    execution_method,
                    maintenance,
                    now if normalized_evidence else None,
                    json.dumps(normalized_evidence, ensure_ascii=False),
                    security_risk,
                    float(confidence),
                    status,
                    now,
                    now,
                ),
            )
        except Exception as exc:
            if "UNIQUE constraint failed: open_resource_registry.official_url" in str(exc):
                raise ValueError("A resource with this official_url is already registered") from exc
            raise
    return {
        "resource_id": entity_id,
        "resource_name": name,
        "purpose": purpose,
        "validation_status": status,
        "ontology_fields": ["name", "purpose", "entity_type"],
        "registry_metadata": "Stored separately from the compact ontology node.",
    }


def link_entities(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("Relationship payload must be an object")
    subject_id = _string(payload.get("subject_id"), "subject_id", 64)
    object_id = _string(payload.get("object_id"), "object_id", 64)
    predicate = _string(payload.get("predicate"), "predicate", 40)
    initialize()
    with connect() as conn:
        _link(conn, subject_id, predicate, object_id)
    return {"subject_id": subject_id, "predicate": predicate, "object_id": object_id}


def search_ontology(
    keyword: str = "",
    limit: int = 30,
    offset: int = 0,
    entity_type: str = "",
    entity_types: tuple[str, ...] | list[str] = (),
    domain: str = "",
    validation_status: str = "",
    sync_catalog: bool = True,
) -> dict[str, Any]:
    if not isinstance(keyword, str) or len(keyword) > 300:
        raise ValueError("keyword must be a string no longer than 300 characters")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer between 1 and 100")
    if not isinstance(offset, int) or isinstance(offset, bool) or not 0 <= offset <= 1000000:
        raise ValueError("offset must be an integer between 0 and 1000000")
    if entity_type and entity_type not in ENTITY_TYPES:
        raise ValueError(f"entity_type must be one of: {', '.join(sorted(ENTITY_TYPES))}")
    if not isinstance(entity_types, (tuple, list)) or any(
        kind not in ENTITY_TYPES for kind in entity_types
    ):
        raise ValueError("entity_types must contain supported ontology entity types")
    if entity_type and entity_types:
        raise ValueError("Use either entity_type or entity_types, not both")
    if not isinstance(domain, str) or len(domain) > 200:
        raise ValueError("domain must be a string no longer than 200 characters")
    if validation_status and validation_status not in VALIDATION_STATUSES:
        raise ValueError(f"validation_status must be one of: {', '.join(sorted(VALIDATION_STATUSES))}")
    if not isinstance(sync_catalog, bool):
        raise ValueError("sync_catalog must be a boolean")
    if sync_catalog:
        sync_existing_resource_catalog()
    select_sql = """SELECT e.entity_id, e.entity_id AS resource_id, e.entity_type, e.name, e.purpose,
                           r.provider, r.official_url, r.github_url, r.domains_json, r.capabilities_json,
                           r.access_method, r.authentication, r.pricing_model, r.free_tier,
                           r.license, r.mcp_available, r.mcp_required, r.maintenance_status,
                           r.last_verified_at, r.verification_evidence_json, r.security_risk,
                           r.confidence, COALESCE(r.validation_status, 'candidate_unverified') AS validation_status"""
    from_sql = """FROM resource_ontology_entities e
                  LEFT JOIN open_resource_registry r ON r.resource_id = e.entity_id"""
    search_conditions = []
    search_params = []
    if keyword.strip():
        from_sql += " JOIN resource_ontology_fts fts ON fts.rowid = e.rowid"
        search_conditions.append("resource_ontology_fts MATCH ?")
        search_params.append('"' + keyword.strip().replace('"', '""') + '"')
    base_conditions = []
    base_params = []
    if entity_type:
        base_conditions.append("e.entity_type = ?")
        base_params.append(entity_type)
    elif entity_types:
        placeholders = ",".join("?" for _ in entity_types)
        base_conditions.append(f"e.entity_type IN ({placeholders})")
        base_params.extend(entity_types)
    if domain:
        base_conditions.append(
            """EXISTS (
                   SELECT 1 FROM resource_ontology_relations relation
                   JOIN resource_ontology_entities domain_entity
                     ON domain_entity.entity_id = relation.object_id
                   WHERE relation.subject_id = e.entity_id
                     AND relation.predicate = 'BELONGS_TO'
                     AND domain_entity.entity_type = 'Domain'
                     AND domain_entity.name = ?
               )"""
        )
        base_params.append(domain)
    if validation_status:
        base_conditions.append(
            "COALESCE(r.validation_status, 'candidate_unverified') = ?"
        )
        base_params.append(validation_status)

    def where_clause(conditions):
        return " WHERE " + " AND ".join(conditions) if conditions else ""

    conditions = search_conditions + base_conditions
    with connect() as conn:
        total_count = conn.execute(
            "SELECT COUNT(DISTINCT e.entity_id) " + from_sql + where_clause(conditions),
            (*search_params, *base_params),
        ).fetchone()[0]
        query_conditions = conditions
        query_params = [*search_params, *base_params]
        if keyword.strip() and not total_count:
            pattern = f"%{keyword.strip()}%"
            query_conditions = ["(e.name LIKE ? OR e.purpose LIKE ?)", *base_conditions]
            query_params = [pattern, pattern, *base_params]
            total_count = conn.execute(
                "SELECT COUNT(DISTINCT e.entity_id) " + from_sql + where_clause(query_conditions),
                query_params,
            ).fetchone()[0]
        rows = [
            dict(row)
            for row in conn.execute(
                select_sql
                + " "
                + from_sql
                + where_clause(query_conditions)
                + " ORDER BY e.name LIMIT ? OFFSET ?",
                (*query_params, limit, offset),
            ).fetchall()
        ]
        domain_options = [
            row["name"]
            for row in conn.execute(
                """SELECT name FROM resource_ontology_entities
                   WHERE entity_type = 'Domain' ORDER BY name"""
            ).fetchall()
        ]
        entity_ids = [row["entity_id"] for row in rows]
        if entity_ids:
            placeholders = ",".join("?" for _ in entity_ids)
            relations = [
                dict(row)
                for row in conn.execute(
                    f"""SELECT r.subject_id, r.predicate, r.object_id,
                               subject.name AS subject_name, subject.entity_type AS subject_type,
                               object.name AS object_name, object.entity_type AS object_type
                        FROM resource_ontology_relations r
                        JOIN resource_ontology_entities subject ON subject.entity_id = r.subject_id
                        JOIN resource_ontology_entities object ON object.entity_id = r.object_id
                        WHERE r.subject_id IN ({placeholders}) OR r.object_id IN ({placeholders})
                        ORDER BY r.created_at DESC LIMIT 200""",
                    (*entity_ids, *entity_ids),
                ).fetchall()
            ]
        else:
            relations = []
    for row in rows:
        for column in ("domains_json", "capabilities_json", "verification_evidence_json"):
            if row.get(column) is not None:
                row[column.removesuffix("_json")] = json.loads(row.pop(column))
        if "mcp_available" in row:
            row["mcp_available"] = bool(row["mcp_available"])
            row["mcp_required"] = bool(row["mcp_required"])
        row["domains"] = list(dict.fromkeys(row.get("domains", [])))
    for relation in relations:
        if relation["predicate"] == "BELONGS_TO" and relation["object_type"] == "Domain":
            resource = next(
                (item for item in rows if item["entity_id"] == relation["subject_id"]),
                None,
            )
            if resource is not None and relation["object_name"] not in resource["domains"]:
                resource["domains"].append(relation["object_name"])
    return {
        "count": len(rows),
        "total_count": total_count,
        "offset": offset,
        "limit": limit,
        "resources": rows,
        "relationships": relations,
        "domain_options": domain_options,
    }


def find_duplicate(name: str, official_url: str = "") -> dict[str, Any] | None:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("name is required")
    initialize()
    with connect() as conn:
        if official_url:
            url = _public_https_url(official_url, "official_url")
            row = conn.execute(
                """SELECT e.entity_id, e.entity_type, e.name, e.purpose, r.official_url
                   FROM open_resource_registry r JOIN resource_ontology_entities e
                     ON e.entity_id = r.resource_id
                   WHERE lower(r.official_url) = lower(?)""",
                (url,),
            ).fetchone()
            if row:
                return dict(row)
        canonical = name.strip().casefold()
        row = conn.execute(
            """SELECT entity_id, entity_type, name, purpose
               FROM resource_ontology_entities WHERE canonical_name = ?
               ORDER BY entity_type LIMIT 1""",
            (canonical,),
        ).fetchone()
    return dict(row) if row else None
