"""Registry for discovered models and metadata-only invocation telemetry."""

from __future__ import annotations

import ipaddress
import json
import re
import uuid
from datetime import datetime, timezone
from urllib.parse import urlsplit

from resource_registry.db import connect


MODEL_TYPES = {
    "hosted_api",
    "hosted_demo",
    "open_weight",
    "local_model",
    "research_model",
    "unclassified_candidate",
}
PRICING_STATUSES = {"free_public", "free_limited", "free_trial", "paid", "unknown"}
VERIFICATION_STATUSES = {
    "candidate_unverified",
    "model_card_reviewed",
    "hosted_api_verified",
    "benchmark_verified",
    "unavailable",
    "research_only",
}
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS model_registry (
    model_id TEXT PRIMARY KEY,
    official_name TEXT NOT NULL,
    provider TEXT NOT NULL,
    source_url TEXT NOT NULL,
    catalog_source TEXT NOT NULL,
    model_type TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    pricing_status TEXT NOT NULL DEFAULT 'unknown',
    service_status TEXT NOT NULL DEFAULT 'unknown',
    verification_status TEXT NOT NULL DEFAULT 'candidate_unverified',
    confidence REAL NOT NULL DEFAULT 0,
    last_verified_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_model_registry_provider
    ON model_registry(provider, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_model_registry_status
    ON model_registry(verification_status, service_status);
CREATE TABLE IF NOT EXISTS model_invocation_log (
    invocation_id TEXT PRIMARY KEY,
    model_id TEXT NOT NULL,
    succeeded INTEGER NOT NULL,
    outcome_code TEXT NOT NULL,
    latency_ms INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_model_invocation_model
    ON model_invocation_log(model_id, created_at DESC);
"""

MODEL_METADATA_DEFAULTS = {
    "architecture": "unknown",
    "parameter_count": "unknown",
    "supported_tasks": [],
    "input_format": "unknown",
    "output_format": "unknown",
    "training_data_scope": "unknown",
    "benchmarks": [],
    "license": "unknown",
    "api_available": "unknown",
    "free_tier": "unknown",
    "authentication": "unknown",
    "local_deployment": "unknown",
    "hardware_requirements": "unknown",
    "inference_speed": "unknown",
    "context_length": None,
    "service_availability": "unknown",
    "maintenance_status": "unknown",
    "security_notes": "unknown",
    "verification_evidence": [],
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def initialize() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA_SQL)


def _text(value, label: str, max_length: int, default: str = "") -> str:
    if value is None:
        value = default
    if not isinstance(value, str) or len(value) > max_length:
        raise ValueError(f"{label} must be a string no longer than {max_length} characters")
    return value.strip()


def _model_id(value) -> str:
    model_id = _text(value, "model_id", 240)
    if not model_id or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]*", model_id):
        raise ValueError("model_id contains unsupported characters")
    return model_id


def _public_url(value) -> str:
    url = _text(value, "source_url", 2048)
    parsed = urlsplit(url)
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
        raise ValueError("source_url must be a public HTTPS URL without embedded credentials")
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        return url
    if not address.is_global:
        raise ValueError("source_url cannot use a private or reserved IP address")
    raise ValueError("source_url must use a public hostname instead of an IP literal")


def _string_list(value, label: str, max_items: int = 50) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > max_items:
        raise ValueError(f"{label} must be an array of at most {max_items} strings")
    results = []
    for item in value:
        if not isinstance(item, str) or not item.strip() or len(item) > 500:
            raise ValueError(f"Every {label} item must be a non-empty string of at most 500 characters")
        if item.strip() not in results:
            results.append(item.strip())
    return results


def _json_list(value, label: str, max_items: int = 50) -> list:
    if not isinstance(value, list) or len(value) > max_items:
        raise ValueError(f"{label} must be an array of at most {max_items} JSON values")
    try:
        json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must contain JSON-compatible values") from exc
    return value


def _save_model(
    *,
    model_id: str,
    official_name: str,
    provider: str,
    source_url: str,
    catalog_source: str,
    model_type: str,
    metadata: dict,
    pricing_status: str,
    service_status: str,
    verification_status: str,
    confidence: float,
    last_verified_at: str | None = None,
) -> None:
    initialize()
    now = _now()
    with connect() as conn:
        conn.execute(
            """INSERT INTO model_registry
               (model_id, official_name, provider, source_url, catalog_source, model_type,
                metadata_json, pricing_status, service_status, verification_status, confidence,
                last_verified_at, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(model_id) DO UPDATE SET
                 official_name=excluded.official_name, provider=excluded.provider,
                 source_url=excluded.source_url, catalog_source=excluded.catalog_source,
                 model_type=excluded.model_type, metadata_json=excluded.metadata_json,
                 pricing_status=excluded.pricing_status, service_status=excluded.service_status,
                 verification_status=CASE
                   WHEN model_registry.verification_status IN ('hosted_api_verified', 'benchmark_verified')
                        AND excluded.verification_status = 'candidate_unverified'
                   THEN model_registry.verification_status
                   ELSE excluded.verification_status END,
                 confidence=excluded.confidence,
                 last_verified_at=COALESCE(excluded.last_verified_at, model_registry.last_verified_at),
                 updated_at=excluded.updated_at""",
            (
                model_id,
                official_name,
                provider,
                source_url,
                catalog_source,
                model_type,
                json.dumps(metadata, ensure_ascii=False, allow_nan=False),
                pricing_status,
                service_status,
                verification_status,
                confidence,
                last_verified_at,
                now,
                now,
            ),
        )


def register_model_candidate(payload: dict) -> dict:
    if not isinstance(payload, dict):
        raise ValueError("Model registration payload must be an object")
    model_id = _model_id(payload.get("model_id"))
    official_name = _text(payload.get("official_name"), "official_name", 300)
    provider = _text(payload.get("provider"), "provider", 200, "unknown")
    if not official_name:
        raise ValueError("official_name is required")
    source_url = _public_url(payload.get("source_url"))
    catalog_source = _text(payload.get("catalog_source"), "catalog_source", 100, "unknown")
    model_type = _text(payload.get("model_type"), "model_type", 40, "research_model")
    if model_type not in MODEL_TYPES:
        raise ValueError(f"Unsupported model_type: {model_type}")

    metadata = dict(MODEL_METADATA_DEFAULTS)
    supplied_metadata = payload.get("metadata", {})
    if not isinstance(supplied_metadata, dict):
        raise ValueError("metadata must be an object")
    unknown_fields = set(supplied_metadata) - set(MODEL_METADATA_DEFAULTS)
    if unknown_fields:
        raise ValueError(f"Unsupported model metadata fields: {', '.join(sorted(unknown_fields))}")
    metadata.update(supplied_metadata)
    metadata["supported_tasks"] = _string_list(metadata["supported_tasks"], "supported_tasks")
    metadata["benchmarks"] = _json_list(metadata["benchmarks"], "benchmarks")
    evidence = _json_list(metadata["verification_evidence"], "verification_evidence", 20)
    for item in evidence:
        if not isinstance(item, dict):
            raise ValueError("Each verification_evidence item must be an object")
        _public_url(item.get("source_url"))
        claim = _text(item.get("claim"), "verification_evidence.claim", 2000)
        if not claim:
            raise ValueError("verification_evidence.claim is required")
        item["method"] = _text(item.get("method"), "verification_evidence.method", 100, "unknown")
        item["result"] = _text(item.get("result"), "verification_evidence.result", 40, "observed")
    metadata["verification_evidence"] = evidence
    for field in (
        "architecture",
        "parameter_count",
        "input_format",
        "output_format",
        "training_data_scope",
        "license",
        "api_available",
        "free_tier",
        "authentication",
        "local_deployment",
        "hardware_requirements",
        "inference_speed",
        "service_availability",
        "maintenance_status",
        "security_notes",
    ):
        metadata[field] = _text(metadata[field], f"metadata.{field}", 2000, "unknown")
    if metadata["context_length"] is not None and (
        not isinstance(metadata["context_length"], int)
        or isinstance(metadata["context_length"], bool)
        or metadata["context_length"] < 0
    ):
        raise ValueError("metadata.context_length must be a non-negative integer or null")

    pricing_status = _text(payload.get("pricing_status"), "pricing_status", 40, "unknown")
    if pricing_status not in PRICING_STATUSES:
        raise ValueError(f"Unsupported pricing_status: {pricing_status}")
    service_status = _text(payload.get("service_status"), "service_status", 80, "unknown")
    verification_status = _text(
        payload.get("verification_status"), "verification_status", 40, "candidate_unverified"
    )
    if verification_status not in VERIFICATION_STATUSES:
        raise ValueError(f"Unsupported verification_status: {verification_status}")
    if verification_status == "hosted_api_verified":
        raise ValueError("hosted_api_verified can only be recorded after a successful hosted API call")
    if verification_status == "model_card_reviewed" and not any(
        item["method"] == "official_model_card" and item["result"] == "passed"
        for item in metadata["verification_evidence"]
    ):
        raise ValueError("model_card_reviewed requires passed official_model_card evidence")
    if verification_status == "benchmark_verified" and (
        not metadata["benchmarks"]
        or not any(
            item["method"] == "unified_benchmark" and item["result"] == "passed"
            for item in metadata["verification_evidence"]
        )
    ):
        raise ValueError("benchmark_verified requires benchmark metadata and passed unified_benchmark evidence")
    if verification_status == "unavailable" and not any(
        item["method"] == "availability_check" and item["result"] == "failed"
        for item in metadata["verification_evidence"]
    ):
        raise ValueError("unavailable requires a failed availability_check evidence record")
    if verification_status == "research_only" and model_type != "research_model":
        raise ValueError("research_only status requires model_type=research_model")
    confidence = payload.get("confidence", 0)
    if (
        not isinstance(confidence, (int, float))
        or isinstance(confidence, bool)
        or not 0 <= confidence <= 1
    ):
        raise ValueError("confidence must be a number between 0 and 1")

    _save_model(
        model_id=model_id,
        official_name=official_name,
        provider=provider,
        source_url=source_url,
        catalog_source=catalog_source,
        model_type=model_type,
        metadata=metadata,
        pricing_status=pricing_status,
        service_status=service_status,
        verification_status=verification_status,
        confidence=float(confidence),
    )
    return {
        "model_id": model_id,
        "official_name": official_name,
        "verification_status": verification_status,
        "metadata_fields": sorted(metadata),
    }


def record_invocation(model: dict, succeeded: bool, outcome_code: str, latency_ms: int) -> None:
    model_id = _model_id(model.get("id"))
    if not isinstance(succeeded, bool):
        raise ValueError("succeeded must be a boolean")
    if not isinstance(latency_ms, int) or latency_ms < 0:
        raise ValueError("latency_ms must be a non-negative integer")
    outcome_code = _text(outcome_code, "outcome_code", 80, "unknown")
    model_name = _text(model.get("name"), "model.name", 300, model_id)
    model_url = _public_url(f"https://openrouter.ai/{model_id}")
    architecture = model.get("architecture") or {}
    pricing = model.get("pricing") or {}
    metadata = dict(MODEL_METADATA_DEFAULTS)
    metadata.update(
        {
            "architecture": _text(architecture.get("modality"), "architecture.modality", 500, "unknown"),
            "supported_tasks": list(architecture.get("output_modalities") or []),
            "input_format": ", ".join(architecture.get("input_modalities") or []) or "unknown",
            "output_format": ", ".join(architecture.get("output_modalities") or []) or "unknown",
            "context_length": model.get("context_length"),
            "api_available": "yes; OpenRouter listed this model at invocation time",
            "free_tier": "prompt and completion prices were both zero in the live catalog; limits may change",
            "authentication": "OpenRouter API key required",
            "service_availability": "available" if succeeded else "request_failed",
            "verification_evidence": ["hosted API invocation passed"] if succeeded else [],
            "security_notes": "Do not use for clinical decisions; check response against trusted sources.",
        }
    )
    if isinstance(model.get("supported_parameters"), list):
        metadata["benchmarks"] = []
        metadata["security_notes"] += " Supported parameters: " + ", ".join(
            str(item)[:80] for item in model["supported_parameters"][:30]
        )
    pricing_status = (
        "free_limited"
        if float(pricing.get("prompt", -1)) == 0 and float(pricing.get("completion", -1)) == 0
        else "unknown"
    )
    _save_model(
        model_id=model_id,
        official_name=model_name,
        provider="OpenRouter",
        source_url=model_url,
        catalog_source="openrouter",
        model_type="hosted_api",
        metadata=metadata,
        pricing_status=pricing_status,
        service_status="available" if succeeded else outcome_code,
        verification_status="hosted_api_verified" if succeeded else "candidate_unverified",
        confidence=1.0 if succeeded else 0.5,
        last_verified_at=_now() if succeeded else None,
    )
    initialize()
    with connect() as conn:
        conn.execute(
            """INSERT INTO model_invocation_log
               (invocation_id, model_id, succeeded, outcome_code, latency_ms, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (str(uuid.uuid4()), model_id, int(succeeded), outcome_code, latency_ms, _now()),
        )


def record_failed_attempt(model_id: str, outcome_code: str, latency_ms: int) -> None:
    model_id = _model_id(model_id)
    if not isinstance(latency_ms, int) or latency_ms < 0:
        raise ValueError("latency_ms must be a non-negative integer")
    outcome_code = _text(outcome_code, "outcome_code", 80, "unknown")
    initialize()
    with connect() as conn:
        conn.execute(
            """INSERT INTO model_invocation_log
               (invocation_id, model_id, succeeded, outcome_code, latency_ms, created_at)
               VALUES (?, ?, 0, ?, ?, ?)""",
            (str(uuid.uuid4()), model_id, outcome_code, latency_ms, _now()),
        )


def search_model_registry(keyword: str = "", limit: int = 20) -> dict:
    if not isinstance(keyword, str) or len(keyword) > 300:
        raise ValueError("keyword must be a string no longer than 300 characters")
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 100:
        raise ValueError("limit must be an integer between 1 and 100")
    initialize()
    params = []
    sql = """SELECT model_id, official_name, provider, source_url, catalog_source,
                    model_type, metadata_json, pricing_status, service_status,
                    verification_status, confidence, last_verified_at, updated_at
             FROM model_registry"""
    if keyword.strip():
        pattern = f"%{keyword.strip()}%"
        sql += """ WHERE model_id LIKE ? OR official_name LIKE ? OR provider LIKE ?
                  OR metadata_json LIKE ?"""
        params.extend((pattern, pattern, pattern, pattern))
    sql += " ORDER BY updated_at DESC LIMIT ?"
    params.append(limit)
    with connect() as conn:
        rows = [dict(row) for row in conn.execute(sql, params).fetchall()]
    for row in rows:
        row["metadata"] = json.loads(row.pop("metadata_json"))
    return {"count": len(rows), "models": rows}
