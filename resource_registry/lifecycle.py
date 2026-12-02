"""Persistent, review-gated resource expansion workflows."""

from __future__ import annotations

import ast
import asyncio
import hashlib
import ipaddress
import json
import os
import re
import socket
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from resource_registry.db import connect


PROJECT_ROOT = Path(__file__).resolve().parents[1]
GENERATED_CONNECTORS = PROJECT_ROOT / "connectors" / "generated"
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS resource_candidates (
    candidate_id TEXT PRIMARY KEY,
    resource_name TEXT NOT NULL,
    source_url TEXT NOT NULL,
    domain_name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    license TEXT NOT NULL DEFAULT '',
    access_method TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'discovered',
    evaluation_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS connector_proposals (
    proposal_id TEXT PRIMARY KEY,
    candidate_id TEXT NOT NULL REFERENCES resource_candidates(candidate_id),
    connector_name TEXT NOT NULL,
    strategy TEXT NOT NULL,
    manifest_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'review_required',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS mcp_registry_entries (
    registry_entry_id TEXT PRIMARY KEY,
    proposal_id TEXT NOT NULL UNIQUE REFERENCES connector_proposals(proposal_id),
    server_id TEXT NOT NULL UNIQUE,
    manifest_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'staged_for_review',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS resource_agent_runs (
    run_id TEXT PRIMARY KEY,
    agent_id TEXT NOT NULL,
    action TEXT NOT NULL,
    status TEXT NOT NULL,
    input_json TEXT NOT NULL,
    output_json TEXT,
    error TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS reusable_agents (
    agent_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    instruction TEXT NOT NULL,
    tools_json TEXT NOT NULL,
    source_task TEXT NOT NULL,
    evidence_summary TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'review_required',
    review_note TEXT,
    usage_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS source_health_checks (
    check_id TEXT PRIMARY KEY,
    resource_id TEXT NOT NULL,
    source_url TEXT NOT NULL,
    status TEXT NOT NULL,
    http_status INTEGER,
    response_ms INTEGER,
    fingerprint TEXT,
    change_detected INTEGER NOT NULL DEFAULT 0,
    detail TEXT,
    checked_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_source_health_resource_time
    ON source_health_checks(resource_id, checked_at DESC);
CREATE TABLE IF NOT EXISTS knowledge_entities (
    entity_id TEXT PRIMARY KEY,
    entity_type TEXT NOT NULL,
    canonical_name TEXT NOT NULL,
    properties_json TEXT NOT NULL,
    provenance_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE(entity_type, canonical_name)
);
CREATE TABLE IF NOT EXISTS knowledge_relations (
    relation_id TEXT PRIMARY KEY,
    subject_id TEXT NOT NULL REFERENCES knowledge_entities(entity_id),
    predicate TEXT NOT NULL,
    object_id TEXT NOT NULL REFERENCES knowledge_entities(entity_id),
    properties_json TEXT NOT NULL,
    provenance_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(subject_id, predicate, object_id)
);
CREATE TABLE IF NOT EXISTS knowledge_events (
    event_id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    summary TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    properties_json TEXT NOT NULL,
    provenance_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(event_type, summary, occurred_at)
);
"""

_SLUG = re.compile(r"[a-z][a-z0-9_]{1,63}\Z")
_AGENT_IDS = {
    "resource_intelligence",
    "mcp_builder",
    "resource_monitor",
    "knowledge_ingestion",
    "agent_learning",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def initialize_schema() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA_SQL)


def _start_run(agent_id: str, action: str, payload: dict[str, Any]) -> str:
    if agent_id not in _AGENT_IDS:
        raise ValueError(f"Unknown lifecycle agent: {agent_id}")
    initialize_schema()
    run_id = str(uuid.uuid4())
    with connect() as conn:
        conn.execute(
            """INSERT INTO resource_agent_runs
               (run_id, agent_id, action, status, input_json, started_at)
               VALUES (?, ?, ?, 'running', ?, ?)""",
            (run_id, agent_id, action, json.dumps(payload, ensure_ascii=False), _now()),
        )
    return run_id


def _finish_run(
    run_id: str,
    status: str,
    output: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    with connect() as conn:
        conn.execute(
            """UPDATE resource_agent_runs
               SET status = ?, output_json = ?, error = ?, finished_at = ?
               WHERE run_id = ?""",
            (
                status,
                json.dumps(output, ensure_ascii=False) if output is not None else None,
                error,
                _now(),
                run_id,
            ),
        )


def _public_https_url(value: Any) -> str:
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError("source_url must be an HTTPS URL no longer than 2048 characters")
    parsed = urlsplit(value.strip())
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
        or parsed.hostname.casefold() == "localhost"
        or parsed.hostname.casefold().endswith(".localhost")
    ):
        raise ValueError("Only public HTTPS URLs without embedded credentials are accepted")
    try:
        ip = ipaddress.ip_address(parsed.hostname)
    except ValueError:
        return value.strip()
    if not ip.is_global:
        raise ValueError("Private, reserved, and local IP addresses are not accepted")
    raise ValueError("Use a public HTTPS hostname instead of an IP literal")


def _json_object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a JSON object")
    try:
        json.dumps(value, ensure_ascii=False, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must contain JSON-compatible values") from exc
    return value


def _record_provenance(item: dict[str, Any], base: dict[str, Any]) -> dict[str, Any]:
    evidence = item.get("evidence")
    if not isinstance(evidence, str) or not evidence.strip() or len(evidence) > 4000:
        raise ValueError("Each knowledge record requires 1–4000 characters of source evidence")
    source_url = item.get("source_url", base["source_url"])
    if source_url is not None and not isinstance(source_url, str):
        raise ValueError("source_url must be a string")
    if source_url:
        source_url = _public_https_url(source_url)
    return {
        **base,
        "source_url": source_url,
        "evidence": evidence.strip(),
    }


def _merge_provenance(existing_json: str | None, provenance: dict[str, Any]) -> str:
    previous = json.loads(existing_json) if existing_json else []
    if isinstance(previous, dict):
        previous = [previous]
    if not isinstance(previous, list):
        raise ValueError("Stored provenance has an invalid shape")
    if provenance not in previous:
        previous.append(provenance)
    return json.dumps(previous, ensure_ascii=False)


def create_candidate(payload: dict[str, Any]) -> dict[str, Any]:
    name = payload.get("resource_name")
    domain = payload.get("domain_name")
    if not isinstance(name, str) or not name.strip() or len(name) > 240:
        raise ValueError("resource_name must contain 1–240 characters")
    if not isinstance(domain, str) or not domain.strip() or len(domain) > 160:
        raise ValueError("domain_name must contain 1–160 characters")
    source_url = _public_https_url(payload.get("source_url"))
    initialize_schema()
    candidate_id = str(uuid.uuid4())
    now = _now()
    description = payload.get("description", "")
    license_name = payload.get("license", "")
    access_method = payload.get("access_method", "")
    for label, value, max_length in (
        ("description", description, 4000),
        ("license", license_name, 500),
        ("access_method", access_method, 500),
    ):
        if not isinstance(value, str) or len(value) > max_length:
            raise ValueError(f"{label} must be a string no longer than {max_length} characters")
    run_id = _start_run("resource_intelligence", "discover", payload)
    try:
        with connect() as conn:
            conn.execute(
                """INSERT INTO resource_candidates
                   (candidate_id, resource_name, source_url, domain_name, description,
                    license, access_method, status, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'discovered', ?, ?)""",
                (
                    candidate_id,
                    name.strip(),
                    source_url,
                    domain.strip(),
                    description,
                    license_name,
                    access_method,
                    now,
                    now,
                ),
            )
        result = {"candidate_id": candidate_id, "status": "discovered"}
        _finish_run(run_id, "completed", result)
        return result
    except Exception as exc:
        _finish_run(run_id, "failed", error=str(exc))
        raise


async def discover_from_gap(
    payload: dict[str, Any],
    model: str,
    ollama_url: str,
) -> dict[str, Any]:
    """Turn a hard question or capability gap into reviewable candidate records."""
    gap = payload.get("gap_description") or payload.get("question") or payload.get("gap")
    max_candidates = payload.get("max_candidates", 3)
    run_id = _start_run(
        "resource_intelligence",
        "discover_from_gap",
        {"gap": gap, "max_candidates": max_candidates},
    )
    try:
        from scripts.capability_gap_discovery import discover_candidates

        proposals = await discover_candidates(
            gap,
            model=model,
            ollama_url=ollama_url,
            max_candidates=max_candidates,
        )
        created = []
        for item in proposals:
            description = item["description"]
            evidence = f"[自动发现依据] {item['rationale']}\n[能力缺口] {str(gap).strip()[:500]}"
            created.append(
                {
                    **item,
                    **create_candidate(
                        {
                            **item,
                            "description": f"{description}\n{evidence}".strip()[:4000],
                        }
                    ),
                }
            )
        result = {
            "gap": str(gap).strip()[:4000],
            "generated_count": len(created),
            "candidates": created,
            "note": "Auto-discovered candidates are unverified; run evaluate before any connector work.",
        }
        _finish_run(run_id, "completed", result)
        return result
    except Exception as exc:
        _finish_run(run_id, "failed", error=str(exc))
        raise


def _candidate(candidate_id: str) -> dict[str, Any]:
    initialize_schema()
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM resource_candidates WHERE candidate_id = ?",
            (candidate_id,),
        ).fetchone()
    if row is None:
        raise ValueError(f"Unknown resource candidate: {candidate_id}")
    return dict(row)


async def evaluate_candidate(
    candidate_id: str,
    model: str,
    ollama_url: str,
) -> dict[str, Any]:
    candidate = _candidate(candidate_id)
    run_id = _start_run(
        "resource_intelligence",
        "evaluate",
        {"candidate_id": candidate_id, "model": model},
    )
    resource = {
        "resource_id": candidate_id,
        "resource_name": candidate["resource_name"],
        "domain_name": candidate["domain_name"],
        "function_description": candidate["description"],
        "source_url": candidate["source_url"],
        "original_license": candidate["license"],
        "access_method": candidate["access_method"],
        "priority": 2,
        "underlying_resource_api_connected_via_mcp": False,
    }
    try:
        from scripts.agent_resource_onboarding import assess_batch

        assessments = await assess_batch([resource], model=model, ollama_url=ollama_url)
        assessment = assessments[0]
        encoded = json.dumps(assessment, ensure_ascii=False)
        with connect() as conn:
            conn.execute(
                """UPDATE resource_candidates SET status = ?, evaluation_json = ?, updated_at = ?
                   WHERE candidate_id = ?""",
                (assessment["decision"], encoded, _now(), candidate_id),
            )
        result = {"candidate_id": candidate_id, "assessment": assessment}
        _finish_run(run_id, "completed", result)
        return result
    except Exception as exc:
        _finish_run(run_id, "failed", error=str(exc))
        raise


def _build_connector_source(
    tool_name: str,
    connector_name: str,
    endpoint: str,
    purpose: str,
) -> str:
    literals = {
        "tool_name": json.dumps(tool_name),
        "connector_name": json.dumps(connector_name),
        "endpoint": json.dumps(endpoint),
        "purpose": json.dumps(purpose),
    }
    return f'''"""Review-gated read-only MCP connector scaffold."""

import json
from datetime import datetime, timezone
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP

CONNECTOR_NAME = {literals["connector_name"]}
ENDPOINT = {literals["endpoint"]}
mcp = FastMCP(CONNECTOR_NAME)
MAX_RESPONSE_BYTES = 2_000_000


@mcp.tool()
async def {tool_name}(arguments: dict[str, Any]) -> str:
    """{purpose} Returns source data with retrieval provenance."""
    if not isinstance(arguments, dict):
        raise ValueError("arguments must be a JSON object")
    async with httpx.AsyncClient(
        timeout=20.0, follow_redirects=False, trust_env=False
    ) as client:
        response = await client.get(ENDPOINT, params=arguments)
        response.raise_for_status()
        if len(response.content) > MAX_RESPONSE_BYTES:
            raise ValueError("Source response exceeds the 2 MB safety limit")
        try:
            data = response.json()
        except ValueError:
            data = response.text
    return json.dumps(
        {{
            "data": data,
            "source_url": str(response.url),
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
        }},
        ensure_ascii=False,
    )


if __name__ == "__main__":
    mcp.run()
'''


def build_connector(payload: dict[str, Any]) -> dict[str, Any]:
    candidate_id = payload.get("candidate_id")
    if not isinstance(candidate_id, str):
        raise ValueError("candidate_id is required")
    candidate = _candidate(candidate_id)
    if candidate["status"] != "candidate" or not candidate["evaluation_json"]:
        raise ValueError("Resource Intelligence Agent must recommend candidate status first")
    strategy = payload.get("strategy", "rest_api")
    if strategy != "rest_api":
        raise ValueError("Code generation currently supports read-only rest_api connectors only")
    endpoint = _public_https_url(payload.get("endpoint"))
    parsed_endpoint = urlsplit(endpoint)
    if parsed_endpoint.query or parsed_endpoint.fragment:
        raise ValueError("endpoint must not include a query string or fragment")
    tool_name = payload.get("tool_name")
    purpose = payload.get("purpose")
    if not isinstance(tool_name, str) or not _SLUG.fullmatch(tool_name):
        raise ValueError("tool_name must use lowercase snake_case")
    if not isinstance(purpose, str) or not purpose.strip() or len(purpose) > 500:
        raise ValueError("purpose must contain 1–500 characters")
    connector_name = payload.get("connector_name") or candidate["resource_name"]
    if not isinstance(connector_name, str) or not connector_name.strip() or len(connector_name) > 160:
        raise ValueError("connector_name must contain 1–160 characters")

    run_id = _start_run("mcp_builder", "build_scaffold", payload)
    proposal_id = str(uuid.uuid4())
    try:
        source = _build_connector_source(
            tool_name,
            connector_name.strip(),
            endpoint,
            purpose.strip().replace('"""', "'''"),
        )
        compile(source, f"{tool_name}.py", "exec")
        ast.parse(source)
        output_dir = GENERATED_CONNECTORS / proposal_id
        output_dir.mkdir(parents=True, exist_ok=False)
        server_path = output_dir / "server.py"
        server_path.write_text(source, encoding="utf-8")
        manifest = {
            "proposal_id": proposal_id,
            "candidate_id": candidate_id,
            "connector_name": connector_name.strip(),
            "strategy": strategy,
            "endpoint": endpoint,
            "tools": [{"name": tool_name, "purpose": purpose.strip()}],
            "server_path": str(server_path.relative_to(PROJECT_ROOT)),
            "validation": "python syntax and AST checks passed; connector not executed",
            "status": "review_required",
        }
        (output_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        now = _now()
        with connect() as conn:
            conn.execute(
                """INSERT INTO connector_proposals
                   (proposal_id, candidate_id, connector_name, strategy, manifest_json,
                    status, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, 'review_required', ?, ?)""",
                (
                    proposal_id,
                    candidate_id,
                    connector_name.strip(),
                    strategy,
                    json.dumps(manifest, ensure_ascii=False),
                    now,
                    now,
                ),
            )
            server_id = f"generated-{proposal_id}"
            conn.execute(
                """INSERT INTO mcp_registry_entries
                   (registry_entry_id, proposal_id, server_id, manifest_json, status,
                    created_at, updated_at)
                   VALUES (?, ?, ?, ?, 'staged_for_review', ?, ?)""",
                (
                    proposal_id,
                    proposal_id,
                    server_id,
                    json.dumps({**manifest, "server_id": server_id}, ensure_ascii=False),
                    now,
                    now,
                ),
            )
        result = manifest
        _finish_run(run_id, "completed", result)
        return result
    except Exception as exc:
        _finish_run(run_id, "failed", error=str(exc))
        raise


def approve_connector(proposal_id: str, approval_note: str) -> dict[str, Any]:
    if not isinstance(approval_note, str) or not approval_note.strip() or len(approval_note) > 1000:
        raise ValueError("A human review note of 1–1000 characters is required")
    run_id = _start_run(
        "mcp_builder",
        "approve_for_manual_release",
        {"proposal_id": proposal_id, "approval_note": approval_note},
    )
    try:
        with connect() as conn:
            row = conn.execute(
                "SELECT manifest_json, status FROM connector_proposals WHERE proposal_id = ?",
                (proposal_id,),
            ).fetchone()
            if row is None:
                raise ValueError(f"Unknown connector proposal: {proposal_id}")
            if row["status"] != "review_required":
                raise ValueError(f"Proposal cannot be approved from status {row['status']}")
            manifest = json.loads(row["manifest_json"])
            manifest["review"] = {"approved_by": "local_operator", "note": approval_note.strip(), "approved_at": _now()}
            conn.execute(
                """UPDATE connector_proposals SET status = 'approved_for_manual_release',
                   manifest_json = ?, updated_at = ? WHERE proposal_id = ?""",
                (json.dumps(manifest, ensure_ascii=False), _now(), proposal_id),
            )
            registry_manifest = {**manifest, "server_id": f"generated-{proposal_id}"}
            conn.execute(
                """UPDATE mcp_registry_entries
                   SET status = 'approved_for_manual_release', manifest_json = ?, updated_at = ?
                   WHERE proposal_id = ?""",
                (json.dumps(registry_manifest, ensure_ascii=False), _now(), proposal_id),
            )
        result = {
            "proposal_id": proposal_id,
            "status": "approved_for_manual_release",
            "note": "The connector remains disabled; add and enable it in the MCP registry only after local code review and contract tests.",
        }
        _finish_run(run_id, "completed", result)
        return result
    except Exception as exc:
        _finish_run(run_id, "failed", error=str(exc))
        raise


def propose_reusable_agent(
    payload: dict[str, Any],
    verified_tools: set[tuple[str, str]],
) -> dict[str, Any]:
    name = payload.get("name")
    description = payload.get("description")
    instruction = payload.get("instruction")
    source_task = payload.get("source_task")
    evidence_summary = payload.get("evidence_summary")
    proposed_tools = payload.get("tools")
    for label, value, maximum in (
        ("name", name, 80),
        ("description", description, 400),
        ("instruction", instruction, 2000),
        ("source_task", source_task, 1000),
        ("evidence_summary", evidence_summary, 2000),
    ):
        if not isinstance(value, str) or not value.strip() or len(value) > maximum:
            raise ValueError(f"{label} must contain 1–{maximum} characters")
    if not isinstance(proposed_tools, list) or not proposed_tools or len(proposed_tools) > 10:
        raise ValueError("tools must contain 1–10 previously successful MCP tools")

    tools = []
    seen = set()
    for item in proposed_tools:
        if not isinstance(item, str) or "/" not in item:
            raise ValueError("Each tool must use the server_id/tool_name format")
        server_id, tool_name = item.split("/", 1)
        if not server_id or not tool_name or (server_id, tool_name) not in verified_tools:
            raise ValueError(f"Tool was not successfully used for this task: {item}")
        if (server_id, tool_name) not in seen:
            tools.append({"server_id": server_id, "tool_name": tool_name})
            seen.add((server_id, tool_name))

    initialize_schema()
    run_id = _start_run(
        "agent_learning",
        "propose_reusable_agent",
        {"name": name, "source_task": source_task, "tools": tools},
    )
    try:
        agent_id = f"learned-{uuid.uuid4().hex[:12]}"
        now = _now()
        auto_approve = os.getenv(
            "GLOBALBRAIN_AUTO_APPROVE_LEARNED_AGENTS", ""
        ).strip().casefold() in {"1", "true", "yes"}
        status = "active" if auto_approve else "review_required"
        review_note = (
            "auto-approved: tools verified successful in source task"
            if auto_approve
            else None
        )
        with connect() as conn:
            conn.execute(
                """INSERT INTO reusable_agents
                   (agent_id, name, description, instruction, tools_json, source_task,
                    evidence_summary, status, review_note, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    agent_id,
                    name.strip(),
                    description.strip(),
                    instruction.strip(),
                    json.dumps(tools, ensure_ascii=False),
                    source_task.strip(),
                    evidence_summary.strip(),
                    status,
                    review_note,
                    now,
                    now,
                ),
            )
        result = {
            "agent_id": agent_id,
            "name": name.strip(),
            "status": status,
            "tools": tools,
            "auto_approved": auto_approve,
        }
        _finish_run(run_id, "completed", result)
        return result
    except Exception as exc:
        _finish_run(run_id, "failed", error=str(exc))
        raise


def approve_reusable_agent(agent_id: str, review_note: str) -> dict[str, Any]:
    if not isinstance(review_note, str) or not review_note.strip() or len(review_note) > 1000:
        raise ValueError("A human review note of 1–1000 characters is required")
    run_id = _start_run(
        "agent_learning",
        "approve_reusable_agent",
        {"agent_id": agent_id, "review_note": review_note},
    )
    try:
        with connect() as conn:
            row = conn.execute(
                "SELECT status FROM reusable_agents WHERE agent_id = ?", (agent_id,)
            ).fetchone()
            if row is None:
                raise ValueError(f"Unknown reusable agent: {agent_id}")
            if row["status"] != "review_required":
                raise ValueError(f"Reusable agent cannot be approved from status {row['status']}")
            conn.execute(
                """UPDATE reusable_agents
                   SET status = 'active', review_note = ?, updated_at = ?
                   WHERE agent_id = ?""",
                (review_note.strip(), _now(), agent_id),
            )
        result = {"agent_id": agent_id, "status": "active"}
        _finish_run(run_id, "completed", result)
        return result
    except Exception as exc:
        _finish_run(run_id, "failed", error=str(exc))
        raise


def _reusable_agents(conn, status: str | None = None) -> list[dict[str, Any]]:
    query = """SELECT agent_id, name, description, instruction, tools_json, source_task,
                      evidence_summary, status, review_note, usage_count, created_at, updated_at
               FROM reusable_agents"""
    params: tuple[str, ...] = ()
    if status is not None:
        query += " WHERE status = ?"
        params = (status,)
    query += " ORDER BY updated_at DESC LIMIT 50"
    agents = []
    for row in conn.execute(query, params).fetchall():
        agent = dict(row)
        agent["tools"] = json.loads(agent.pop("tools_json"))
        agents.append(agent)
    return agents


def active_reusable_agents() -> list[dict[str, Any]]:
    initialize_schema()
    with connect() as conn:
        return _reusable_agents(conn, "active")


def increment_reusable_agent_usage(agent_id: str) -> None:
    initialize_schema()
    with connect() as conn:
        conn.execute(
            """UPDATE reusable_agents SET usage_count = usage_count + 1, updated_at = ?
               WHERE agent_id = ? AND status = 'active'""",
            (_now(), agent_id),
        )


def _resolve_public_host(host: str) -> bool:
    try:
        addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        return False
    return bool(addresses) and all(ipaddress.ip_address(item[4][0]).is_global for item in addresses)


def _normalize_monitor_source_url(value: str) -> str:
    candidate = value.strip()
    if "://" not in candidate:
        candidate = "https://" + candidate
    return _public_https_url(candidate)


async def _check_source(resource: dict[str, Any], semaphore: asyncio.Semaphore) -> dict[str, Any]:
    resource_id = resource["resource_id"]
    source_url = resource["source_url"]
    started = asyncio.get_running_loop().time()
    status = "error"
    http_status = None
    fingerprint = None
    detail = ""
    response_ms = None
    try:
        url = _normalize_monitor_source_url(source_url)
        host = urlsplit(url).hostname
        if not await asyncio.to_thread(_resolve_public_host, host):
            raise ValueError("Hostname did not resolve exclusively to public IP addresses")
        async with semaphore:
            async with httpx.AsyncClient(
                timeout=8.0, follow_redirects=False, trust_env=False
            ) as client:
                response = await client.head(url)
        response_ms = round((asyncio.get_running_loop().time() - started) * 1000)
        http_status = response.status_code
        if 200 <= response.status_code < 300:
            status = "healthy"
        elif 300 <= response.status_code < 400:
            status = "redirect"
        else:
            status = "http_error"
        selected_headers = {
            key: response.headers.get(key, "")
            for key in ("etag", "last-modified", "content-type")
        }
        fingerprint = hashlib.sha256(
            json.dumps(
                {"status": status, "headers": selected_headers},
                sort_keys=True,
            ).encode("utf-8")
        ).hexdigest()
        detail = "HEAD request only; no response body fetched"
    except (httpx.HTTPError, ValueError, OSError) as exc:
        response_ms = round((asyncio.get_running_loop().time() - started) * 1000)
        detail = str(exc)

    with connect() as conn:
        previous = conn.execute(
            """SELECT fingerprint FROM source_health_checks
               WHERE resource_id = ? AND fingerprint IS NOT NULL
               ORDER BY checked_at DESC LIMIT 1""",
            (resource_id,),
        ).fetchone()
        changed = bool(
            fingerprint and previous and previous["fingerprint"] != fingerprint
        )
        conn.execute(
            """INSERT INTO source_health_checks
               (check_id, resource_id, source_url, status, http_status, response_ms,
                fingerprint, change_detected, detail, checked_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                str(uuid.uuid4()),
                resource_id,
                source_url,
                status,
                http_status,
                response_ms,
                fingerprint,
                int(changed),
                detail,
                _now(),
            ),
        )
    return {
        "resource_id": resource_id,
        "resource_name": resource["resource_name"],
        "status": status,
        "http_status": http_status,
        "response_ms": response_ms,
        "change_detected": changed,
        "detail": detail,
    }


async def monitor_resources(limit: int = 10) -> dict[str, Any]:
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 25:
        raise ValueError("limit must be an integer between 1 and 25")
    run_id = _start_run("resource_monitor", "check_registered_sources", {"limit": limit})
    try:
        with connect() as conn:
            resources = [
                dict(row)
                for row in conn.execute(
                    """SELECT resource_id, resource_name, source_url FROM resources
                       WHERE source_url IS NOT NULL AND source_url != ''
                       ORDER BY resource_id LIMIT ?""",
                    (limit,),
                ).fetchall()
            ]
        semaphore = asyncio.Semaphore(5)
        checks = await asyncio.gather(
            *(_check_source(resource, semaphore) for resource in resources)
        )
        result = {
            "checked_count": len(checks),
            "healthy_count": sum(item["status"] == "healthy" for item in checks),
            "change_count": sum(item["change_detected"] for item in checks),
            "checks": checks,
            "scope": "Registered resource URLs only; HTTPS HEAD requests, no body fetch or redirects.",
        }
        _finish_run(run_id, "completed", result)
        return result
    except Exception as exc:
        _finish_run(run_id, "failed", error=str(exc))
        raise


def ingest_knowledge(payload: dict[str, Any]) -> dict[str, Any]:
    source_resource_id = payload.get("source_resource_id")
    if not isinstance(source_resource_id, str) or not source_resource_id:
        raise ValueError("source_resource_id is required")
    entities = payload.get("entities", [])
    relations = payload.get("relations", [])
    events = payload.get("events", [])
    for label, values in (("entities", entities), ("relations", relations), ("events", events)):
        if not isinstance(values, list) or len(values) > 100:
            raise ValueError(f"{label} must be an array with at most 100 records")
    initialize_schema()
    run_id = _start_run("knowledge_ingestion", "ingest_graph_records", payload)
    now = _now()
    try:
        with connect() as conn:
            source = conn.execute(
                "SELECT source_url, original_license FROM resources WHERE resource_id = ?",
                (source_resource_id,),
            ).fetchone()
            if source is None:
                raise ValueError(f"Unknown provenance resource: {source_resource_id}")
            base_provenance = {
                "source_resource_id": source_resource_id,
                "source_url": source["source_url"],
                "license": source["original_license"],
                "retrieved_at": now,
            }
            ids: dict[str, str] = {}
            for item in entities:
                if not isinstance(item, dict):
                    raise ValueError("Each entity must be an object")
                kind, name = item.get("type"), item.get("name")
                if not isinstance(kind, str) or not kind.strip() or len(kind) > 100:
                    raise ValueError("Entity type must contain 1–100 characters")
                if not isinstance(name, str) or not name.strip() or len(name) > 500:
                    raise ValueError("Entity name must contain 1–500 characters")
                properties = _json_object(item.get("properties", {}), "entity properties")
                provenance = _record_provenance(item, base_provenance)
                canonical_type = kind.strip().casefold()
                canonical_name = name.strip().casefold()
                canonical = f"{canonical_type}:{canonical_name}"
                entity_id = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
                external_id = item.get("external_id")
                if external_id is not None and not isinstance(external_id, str):
                    raise ValueError("external_id must be a string")
                if external_id:
                    ids[external_id] = entity_id
                previous = conn.execute(
                    """SELECT provenance_json FROM knowledge_entities
                       WHERE entity_type = ? AND canonical_name = ?""",
                    (canonical_type, canonical_name),
                ).fetchone()
                provenance_json = _merge_provenance(
                    previous["provenance_json"] if previous else None,
                    provenance,
                )
                conn.execute(
                    """INSERT INTO knowledge_entities
                       (entity_id, entity_type, canonical_name, properties_json,
                        provenance_json, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(entity_type, canonical_name) DO UPDATE SET
                           properties_json = excluded.properties_json,
                           provenance_json = excluded.provenance_json,
                           updated_at = excluded.updated_at""",
                    (
                        entity_id,
                        canonical_type,
                        canonical_name,
                        json.dumps(properties, ensure_ascii=False),
                        provenance_json,
                        now,
                        now,
                    ),
                )
                stored = conn.execute(
                    """SELECT entity_id FROM knowledge_entities
                       WHERE entity_type = ? AND canonical_name = ?""",
                    (canonical_type, canonical_name),
                ).fetchone()
                if external_id:
                    ids[external_id] = stored["entity_id"]
            inserted_relations = 0
            for item in relations:
                if not isinstance(item, dict):
                    raise ValueError("Each relation must be an object")
                subject, predicate, object_ = (
                    item.get("subject"),
                    item.get("predicate"),
                    item.get("object"),
                )
                if not all(
                    isinstance(value, str) and value and len(value) <= 500
                    for value in (subject, predicate, object_)
                ):
                    raise ValueError("Relations require subject, predicate, and object strings")
                subject_id, object_id = ids.get(subject, subject), ids.get(object_, object_)
                for entity_id in (subject_id, object_id):
                    if not conn.execute(
                        "SELECT 1 FROM knowledge_entities WHERE entity_id = ?", (entity_id,)
                    ).fetchone():
                        raise ValueError(f"Relation references unknown entity: {entity_id}")
                relation_id = hashlib.sha256(
                    f"{subject_id}|{predicate}|{object_id}".encode("utf-8")
                ).hexdigest()
                properties = _json_object(item.get("properties", {}), "relation properties")
                provenance = _record_provenance(item, base_provenance)
                previous = conn.execute(
                    """SELECT provenance_json FROM knowledge_relations
                       WHERE subject_id = ? AND predicate = ? AND object_id = ?""",
                    (subject_id, predicate, object_id),
                ).fetchone()
                provenance_json = _merge_provenance(
                    previous["provenance_json"] if previous else None,
                    provenance,
                )
                conn.execute(
                    """INSERT INTO knowledge_relations
                       (relation_id, subject_id, predicate, object_id, properties_json,
                        provenance_json, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(subject_id, predicate, object_id) DO UPDATE SET
                           provenance_json = excluded.provenance_json""",
                    (
                        relation_id,
                        subject_id,
                        predicate,
                        object_id,
                        json.dumps(properties, ensure_ascii=False),
                        provenance_json,
                        now,
                    ),
                )
                inserted_relations += int(previous is None)
            inserted_events = 0
            for item in events:
                if not isinstance(item, dict):
                    raise ValueError("Each event must be an object")
                event_type, summary = item.get("type"), item.get("summary")
                occurred_at = item.get("occurred_at") or now
                if not isinstance(event_type, str) or not event_type.strip():
                    raise ValueError("Event type is required")
                if not isinstance(summary, str) or not summary.strip() or len(summary) > 2000:
                    raise ValueError("Event summary must contain 1–2000 characters")
                if not isinstance(occurred_at, str) or len(occurred_at) > 64:
                    raise ValueError("occurred_at must be an ISO date/time string")
                properties = _json_object(item.get("properties", {}), "event properties")
                provenance = _record_provenance(item, base_provenance)
                event_type = event_type.strip()
                summary = summary.strip()
                previous = conn.execute(
                    """SELECT provenance_json FROM knowledge_events
                       WHERE event_type = ? AND summary = ? AND occurred_at = ?""",
                    (event_type, summary, occurred_at),
                ).fetchone()
                provenance_json = _merge_provenance(
                    previous["provenance_json"] if previous else None,
                    provenance,
                )
                event_id = hashlib.sha256(f"{event_type}|{summary}|{occurred_at}".encode("utf-8")).hexdigest()
                conn.execute(
                    """INSERT INTO knowledge_events
                       (event_id, event_type, summary, occurred_at, properties_json,
                        provenance_json, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(event_type, summary, occurred_at) DO UPDATE SET
                           provenance_json = excluded.provenance_json""",
                    (
                        event_id,
                        event_type,
                        summary,
                        occurred_at,
                        json.dumps(properties, ensure_ascii=False),
                        provenance_json,
                        now,
                    ),
                )
                inserted_events += int(previous is None)
        result = {
            "entity_count": len(entities),
            "relation_count": inserted_relations,
            "event_count": inserted_events,
            "source_resource_id": source_resource_id,
            "provenance": base_provenance,
        }
        _finish_run(run_id, "completed", result)
        return result
    except Exception as exc:
        _finish_run(run_id, "failed", error=str(exc))
        raise


def lifecycle_overview() -> dict[str, Any]:
    initialize_schema()
    with connect() as conn:
        candidates = [
            dict(row)
            for row in conn.execute(
                """SELECT candidate_id, resource_name, source_url, domain_name, status,
                          created_at, updated_at
                   FROM resource_candidates ORDER BY updated_at DESC LIMIT 100"""
            ).fetchall()
        ]
        proposals = [
            dict(row)
            for row in conn.execute(
                """SELECT proposal_id, candidate_id, connector_name, strategy, status,
                          created_at, updated_at
                   FROM connector_proposals ORDER BY created_at DESC LIMIT 100"""
            ).fetchall()
        ]
        registry_entries = [
            dict(row)
            for row in conn.execute(
                """SELECT registry_entry_id, proposal_id, server_id, status,
                          created_at, updated_at
                   FROM mcp_registry_entries ORDER BY created_at DESC LIMIT 100"""
            ).fetchall()
        ]
        runs = [
            dict(row)
            for row in conn.execute(
                """SELECT run_id, agent_id, action, status, error, started_at, finished_at
                   FROM resource_agent_runs ORDER BY started_at DESC LIMIT 50"""
            ).fetchall()
        ]
        health_checks = conn.execute(
            "SELECT status, COUNT(*) AS count FROM source_health_checks GROUP BY status"
        ).fetchall()
        graph = {
            table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("knowledge_entities", "knowledge_relations", "knowledge_events")
        }
        reusable_agents = _reusable_agents(conn)
    return {
        "agents": [
            {"id": "resource_intelligence", "name": "Resource Intelligence Agent", "status": "ready"},
            {"id": "mcp_builder", "name": "MCP Builder Agent", "status": "ready"},
            {"id": "resource_monitor", "name": "Resource Monitor Agent", "status": "ready"},
        ],
        "candidates": candidates,
        "connector_proposals": proposals,
        "reusable_agents": reusable_agents,
        "mcp_registry": registry_entries,
        "recent_runs": runs,
        "health_checks_by_status": {row["status"]: row["count"] for row in health_checks},
        "knowledge_graph": graph,
        "safety": {
            "connector_execution": "disabled until reviewed and manually added to MCP registry",
            "reusable_agents": "proposals are inert until human approval (or explicit GLOBALBRAIN_AUTO_APPROVE_LEARNED_AGENTS=true); active profiles are callable via the learned-agents MCP server, can use only evidence-verified MCP tools, and execute no generated code",
            "source_monitoring": "registered HTTPS resource URLs only; HEAD requests; no redirects",
            "knowledge_provenance": "every graph record is tied to a registered resource",
        },
    }
