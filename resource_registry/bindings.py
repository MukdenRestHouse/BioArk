"""Invocation bindings: how a registered resource is actually called.

The ontology says what a resource can do. A binding says how to call it. Two
kinds exist and both are plain data, never generated code:

* ``mcp_tool``  - a tool of one of the project's MCP servers;
* ``http_get``  - a declarative read-only HTTPS GET request (URL template,
  query parameters, where the result sits in the JSON response).

Bindings come from seed files (``ontology/seed/builtin_tools.jsonl`` and
``http_bindings.jsonl``) or are synthesised from documentation at run time
(``resource_registry.acquisition``). A binding only counts as ``verified`` after
a real call returned data; every later call updates its success statistics.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import re
import socket
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote, urlsplit

from resource_registry import ontology_base
from resource_registry.db import connect

MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_SPEC_BYTES = 4096
MAX_SYNTHESISED_BINDINGS = 2000
HTTP_TIMEOUT = 30.0
INPUT_TYPES = {"string", "integer", "number", "number_list"}
USER_AGENT = "BioArk-Runtime/1.0 (read-only public data access)"
SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS invocation_bindings (
    binding_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    purpose TEXT NOT NULL,
    capabilities_json TEXT NOT NULL DEFAULT '[]',
    spec_json TEXT NOT NULL,
    inputs_json TEXT NOT NULL DEFAULT '[]',
    origin TEXT NOT NULL,
    source_url TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'draft',
    verified_at TEXT,
    success_count INTEGER NOT NULL DEFAULT 0,
    failure_count INTEGER NOT NULL DEFAULT 0,
    consecutive_failures INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    last_used_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS binding_capabilities (
    binding_id TEXT NOT NULL REFERENCES invocation_bindings(binding_id) ON DELETE CASCADE,
    capability_id TEXT NOT NULL,
    PRIMARY KEY (binding_id, capability_id)
);
CREATE TABLE IF NOT EXISTS acquisition_attempts (
    capability_id TEXT NOT NULL,
    source_url TEXT NOT NULL,
    attempted_at TEXT NOT NULL,
    outcome TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (capability_id, source_url)
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def initialize() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA_SQL)
        columns = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(invocation_bindings)").fetchall()
        }
        if "consecutive_failures" not in columns:
            conn.execute(
                "ALTER TABLE invocation_bindings ADD COLUMN consecutive_failures INTEGER NOT NULL DEFAULT 0"
            )


def normalize_inputs(value: Any) -> list[dict[str, Any]]:
    """Validate the input declarations of a binding."""
    if not isinstance(value, list) or len(value) > 12:
        raise ValueError("inputs must be an array of at most 12 declarations")
    inputs = []
    seen = set()
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("Each input must be an object")
        name = item.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,39}", name):
            raise ValueError("Input names must be identifiers of at most 40 characters")
        if name in seen:
            raise ValueError(f"Duplicate input name: {name}")
        seen.add(name)
        kind = item.get("type", "string")
        if kind not in INPUT_TYPES:
            raise ValueError(f"Unsupported input type: {kind}")
        entry: dict[str, Any] = {
            "name": name,
            "type": kind,
            "description": str(item.get("description") or "")[:300],
            "example": item.get("example"),
            "required": bool(item.get("required", "default" not in item)),
        }
        if "default" in item:
            entry["default"] = item["default"]
        if isinstance(item.get("enum"), list) and item["enum"]:
            entry["enum"] = [str(option)[:60] for option in item["enum"][:20]]
        inputs.append(entry)
    return inputs


def _placeholders(text: str) -> set[str]:
    return set(re.findall(r"\{([A-Za-z_][A-Za-z0-9_]{0,39})\}", text))


def normalize_http_spec(spec: Any, inputs: list[dict[str, Any]]) -> dict[str, Any]:
    """Validate a declarative GET request. Raises ValueError with a precise reason."""
    if not isinstance(spec, dict):
        raise ValueError("spec must be an object")
    base_url = spec.get("base_url")
    if not isinstance(base_url, str) or len(base_url) > 300:
        raise ValueError("base_url must be a string")
    parsed = urlsplit(base_url.strip())
    host = parsed.hostname or ""
    if (
        parsed.scheme != "https"
        or not host
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
        or parsed.query
        or parsed.fragment
        or "{" in base_url
        or host.casefold() == "localhost"
        or host.casefold().endswith((".localhost", ".local", ".internal"))
        or "." not in host
    ):
        raise ValueError("base_url must be a public https:// address without query, credentials or placeholders")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError("base_url must use a hostname, not an IP address")
    path = spec.get("path", "")
    if not isinstance(path, str) or len(path) > 400 or any(char in path for char in "?#\\ \n\r"):
        raise ValueError("path must be a URL path without a query string")
    if path and not path.startswith("/"):
        path = "/" + path
    if ".." in path.split("/"):
        raise ValueError("path must not contain '..'")
    params = spec.get("query_params", {})
    if not isinstance(params, dict) or len(params) > 20:
        raise ValueError("query_params must be an object with at most 20 entries")
    clean_params = {}
    for key, value in params.items():
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.\-\[\]]{1,60}", key):
            raise ValueError(f"Invalid query parameter name: {key!r}")
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise ValueError(f"Query parameter {key} must be a string or number")
        clean_params[key] = value if isinstance(value, str) else str(value)
        if len(clean_params[key]) > 300:
            raise ValueError(f"Query parameter {key} is too long")
    result_path = spec.get("result_path", "")
    if not isinstance(result_path, str) or not re.fullmatch(r"[A-Za-z0-9_.\-]{0,120}", result_path):
        raise ValueError("result_path must be a dotted path such as results or data.items")
    declared = {item["name"] for item in inputs}
    used = _placeholders(path) | {name for value in clean_params.values() for name in _placeholders(value)}
    if used - declared:
        raise ValueError(f"Placeholders without a declared input: {sorted(used - declared)}")
    if declared - used:
        raise ValueError(f"Declared inputs that are never used: {sorted(declared - used)}")
    normalized = {
        "base_url": f"https://{host}{parsed.path.rstrip('/')}",
        "path": path,
        "query_params": clean_params,
        "result_path": result_path,
    }
    if len(json.dumps(normalized, ensure_ascii=False)) > MAX_SPEC_BYTES:
        raise ValueError("spec is too large")
    return normalized


def binding_id_for(kind: str, spec: dict[str, Any]) -> str:
    digest = hashlib.sha256(json.dumps([kind, spec], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return f"{'mcp' if kind == 'mcp_tool' else 'http'}_{digest[:12]}"


def save_binding(
    *,
    kind: str,
    name: str,
    purpose: str,
    capabilities: list[str],
    spec: dict[str, Any],
    inputs: list[dict[str, Any]],
    origin: str,
    source_url: str = "",
    status: str = "draft",
) -> str:
    """Insert or refresh a binding. Run statistics of an existing binding are kept."""
    if kind not in {"mcp_tool", "http_get"}:
        raise ValueError(f"Unsupported binding kind: {kind}")
    inputs = normalize_inputs(inputs)
    if kind == "http_get":
        spec = normalize_http_spec(spec, inputs)
    else:
        if not isinstance(spec, dict) or not all(
            isinstance(spec.get(key), str) and re.fullmatch(r"[A-Za-z0-9_\-]{1,80}", spec[key])
            for key in ("server", "tool")
        ):
            raise ValueError("mcp_tool spec needs a server id and a tool name")
        spec = {"server": spec["server"], "tool": spec["tool"]}
    known = {row["id"] for row in ontology_base.load_seed()["capabilities"]}
    capabilities = [item for item in dict.fromkeys(capabilities) if item in known]
    if not capabilities:
        raise ValueError("A binding must implement at least one known capability")
    initialize()
    binding_id = binding_id_for(kind, spec)
    now = _now()
    with connect() as conn:
        if origin == "synthesized":
            total = conn.execute(
                "SELECT COUNT(*) FROM invocation_bindings WHERE origin = 'synthesized'"
            ).fetchone()[0]
            if total >= MAX_SYNTHESISED_BINDINGS:
                raise ValueError("The limit of synthesised bindings has been reached")
        conn.execute(
            """INSERT INTO invocation_bindings
               (binding_id, kind, name, purpose, capabilities_json, spec_json, inputs_json,
                origin, source_url, status, verified_at, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(binding_id) DO UPDATE SET
                   name = excluded.name, purpose = excluded.purpose,
                   capabilities_json = excluded.capabilities_json,
                   inputs_json = excluded.inputs_json, source_url = excluded.source_url,
                   updated_at = excluded.updated_at""",
            (
                binding_id,
                kind,
                str(name)[:120],
                str(purpose)[:400],
                json.dumps(capabilities),
                json.dumps(spec, ensure_ascii=False),
                json.dumps(inputs, ensure_ascii=False),
                origin,
                str(source_url)[:500],
                status,
                now if status == "verified" else None,
                now,
                now,
            ),
        )
        conn.execute("DELETE FROM binding_capabilities WHERE binding_id = ?", (binding_id,))
        conn.executemany(
            "INSERT INTO binding_capabilities(binding_id, capability_id) VALUES (?, ?)",
            [(binding_id, capability_id) for capability_id in capabilities],
        )
    return binding_id


def sync_seed_bindings() -> dict[str, int]:
    """Register the bindings declared in the seed files. Idempotent."""
    seed = ontology_base.load_seed()
    initialize()
    kept = set()
    for row in seed["builtin_tools"]:
        kept.add(
            save_binding(
                kind="mcp_tool",
                name=row["tool"],
                purpose=row["p"],
                capabilities=row.get("cap", []),
                spec={"server": row["server"], "tool": row["tool"]},
                inputs=row.get("in", []),
                origin="builtin",
            )
        )
    path = ontology_base.seed_dir() / "http_bindings.jsonl"
    http_rows = ontology_base._read_jsonl(path) if path.exists() else []
    for row in http_rows:
        kept.add(
            save_binding(
                kind="http_get",
                name=row["name"],
                purpose=row["p"],
                capabilities=row.get("cap", []),
                spec=row["spec"],
                inputs=row.get("in", []),
                origin="seed",
                source_url=row.get("doc", ""),
            )
        )
    with connect() as conn:
        stale = [
            row["binding_id"]
            for row in conn.execute(
                "SELECT binding_id FROM invocation_bindings WHERE origin IN ('builtin', 'seed')"
            ).fetchall()
            if row["binding_id"] not in kept
        ]
        for binding_id in stale:
            conn.execute("DELETE FROM binding_capabilities WHERE binding_id = ?", (binding_id,))
            conn.execute("DELETE FROM invocation_bindings WHERE binding_id = ?", (binding_id,))
    return {"builtin": len(seed["builtin_tools"]), "http_seed": len(http_rows), "removed": len(stale)}


def _row_to_binding(row) -> dict[str, Any]:
    return {
        "binding_id": row["binding_id"],
        "kind": row["kind"],
        "name": row["name"],
        "purpose": row["purpose"],
        "capabilities": json.loads(row["capabilities_json"]),
        "spec": json.loads(row["spec_json"]),
        "inputs": json.loads(row["inputs_json"]),
        "origin": row["origin"],
        "source_url": row["source_url"],
        "status": row["status"],
        "verified_at": row["verified_at"],
        "success_count": row["success_count"],
        "failure_count": row["failure_count"],
        "last_error": row["last_error"],
    }


def get_binding(binding_id: str) -> dict[str, Any] | None:
    initialize()
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM invocation_bindings WHERE binding_id = ?", (binding_id,)
        ).fetchone()
    return _row_to_binding(row) if row else None


def bindings_for_capability(capability_id: str, limit: int = 6) -> list[dict[str, Any]]:
    """Usable bindings for a capability: verified first, then by success rate."""
    initialize()
    with connect() as conn:
        rows = conn.execute(
            """SELECT b.* FROM invocation_bindings b
               JOIN binding_capabilities c ON c.binding_id = b.binding_id
               WHERE c.capability_id = ? AND b.status != 'failed'
               ORDER BY (b.status = 'verified') DESC,
                        (b.success_count + 1.0) / (b.success_count + b.failure_count + 2.0) DESC,
                        (b.origin = 'synthesized'), b.name
               LIMIT ?""",
            (capability_id, limit),
        ).fetchall()
    return [_row_to_binding(row) for row in rows]


def record_result(binding_id: str, success: bool, error: str = "") -> None:
    """Update run statistics; three consecutive failures disable a binding.

    A previously verified binding is also demoted to ``failed`` after three
    consecutive runtime failures so a stale endpoint stops being preferred.
    A later success restores ``verified``.
    """
    now = _now()
    initialize()
    with connect() as conn:
        if success:
            conn.execute(
                """UPDATE invocation_bindings SET success_count = success_count + 1,
                       consecutive_failures = 0,
                       status = 'verified', verified_at = ?, last_error = '', last_used_at = ?,
                       updated_at = ? WHERE binding_id = ?""",
                (now, now, now, binding_id),
            )
        else:
            conn.execute(
                """UPDATE invocation_bindings SET failure_count = failure_count + 1,
                       consecutive_failures = consecutive_failures + 1,
                       last_error = ?, last_used_at = ?, updated_at = ?,
                       status = CASE WHEN consecutive_failures + 1 >= 3
                                          AND (origin = 'synthesized' OR status = 'verified')
                                     THEN 'failed' ELSE status END
                   WHERE binding_id = ?""",
                (str(error)[:300], now, now, binding_id),
            )


def coerce_arguments(binding: dict[str, Any], arguments: Any) -> dict[str, Any]:
    """Check model-supplied arguments against the declared inputs."""
    if not isinstance(arguments, dict):
        raise ValueError("arguments must be an object")
    values: dict[str, Any] = {}
    for item in binding["inputs"]:
        name = item["name"]
        value = arguments.get(name)
        if value is None or (isinstance(value, str) and not value.strip()):
            if "default" in item:
                value = item["default"]
            elif item["required"]:
                raise ValueError(f"Missing required argument: {name}")
            else:
                continue
        if isinstance(value, bool) or isinstance(value, (dict,)):
            raise ValueError(f"Argument {name} has an unsupported type")
        if item["type"] == "number_list":
            parts = (
                value
                if isinstance(value, list)
                else re.split(r"[,\s，;；]+", str(value).strip("[] "))
            )
            try:
                numbers = [float(part) for part in parts if str(part).strip()]
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Argument {name} must be a list of numbers") from exc
            if not numbers or len(numbers) > 5000 or any(n != n or abs(n) > 1e15 for n in numbers):
                raise ValueError(f"Argument {name} must contain 1-5000 finite numbers")
            values[name] = numbers
            continue
        if item["type"] == "string":
            if isinstance(value, list):
                raise ValueError(f"Argument {name} must be a string")
            value = str(value).strip()
            if len(value) > 300:
                raise ValueError(f"Argument {name} is longer than 300 characters")
            if item.get("enum") and value not in item["enum"]:
                raise ValueError(f"Argument {name} must be one of {item['enum']}")
        elif item["type"] in {"integer", "number"}:
            try:
                number = float(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Argument {name} must be a number") from exc
            if number != number or abs(number) > 1e12:
                raise ValueError(f"Argument {name} is out of range")
            value = int(number) if item["type"] == "integer" else number
        values[name] = value
    return values


def build_request(spec: dict[str, Any], values: dict[str, Any]) -> tuple[str, dict[str, str]]:
    """Fill the URL template. Path values are percent-encoded; httpx encodes query values."""

    def fill(template: str, encode: bool) -> str:
        def replace(match):
            name = match.group(1)
            if name not in values:
                return ""
            text = str(values[name])
            return quote(text, safe="") if encode else text

        return re.sub(r"\{([A-Za-z_][A-Za-z0-9_]{0,39})\}", replace, template)

    url = spec["base_url"] + fill(spec["path"], True)
    params = {}
    for key, template in spec["query_params"].items():
        needed = _placeholders(template)
        if needed and not all(name in values for name in needed):
            continue  # an optional input was left out: drop the whole parameter
        params[key] = fill(template, False)
    return url, params


def _host_is_public(host: str) -> bool:
    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
    except OSError:
        return False
    return bool(addresses) and all(ipaddress.ip_address(address).is_global for address in addresses)


def extract_result(payload: Any, result_path: str) -> Any:
    current = payload
    for part in [segment for segment in result_path.split(".") if segment]:
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            available = list(current)[:12] if isinstance(current, dict) else type(current).__name__
            raise ValueError(f"result_path segment '{part}' not found; available: {available}")
    return current


def is_empty_result(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


async def execute_http(binding: dict[str, Any], arguments: dict[str, Any], client=None) -> dict[str, Any]:
    """Run one declarative GET request and return the extracted result."""
    values = coerce_arguments(binding, arguments)
    spec = binding["spec"]
    url, params = build_request(spec, values)
    host = urlsplit(url).hostname or ""
    if not await asyncio.to_thread(_host_is_public, host):
        raise RuntimeError(f"{host} does not resolve to a public address")

    async def send(http):
        response = await http.get(url, params=params)
        if response.status_code >= 400:
            raise RuntimeError(f"HTTP {response.status_code}: {response.text[:200]}")
        if response.status_code != 200:
            raise RuntimeError(f"Unexpected HTTP status {response.status_code} (redirects are not followed)")
        if len(response.content) > MAX_RESPONSE_BYTES:
            raise RuntimeError("Response exceeded the 2 MB limit")
        try:
            return response.json(), str(response.url)
        except ValueError as exc:
            raise RuntimeError("Response was not JSON") from exc

    if client is not None:
        payload, final_url = await send(client)
    else:
        import httpx

        async with httpx.AsyncClient(
            timeout=HTTP_TIMEOUT,
            follow_redirects=False,
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        ) as http:
            payload, final_url = await send(http)
    return {
        "data": extract_result(payload, spec["result_path"]),
        "source_url": final_url,
        "retrieved_at": _now(),
    }


def compact(value: Any, budget: int = 3500) -> Any:
    """Shrink a tool result so it fits the local model's context.

    Lists of scalars keep up to 60 items (enough for a yearly or monthly
    series); lists of objects keep fewer, and how many were dropped is stated.
    """

    def shrink(item: Any, depth: int, rows: int, text: int) -> Any:
        if isinstance(item, str):
            return item if len(item) <= text else item[: text - 1] + "…"
        if isinstance(item, (int, float, bool)) or item is None:
            return round(item, 6) if isinstance(item, float) else item
        if depth >= 6:
            return "…"
        if isinstance(item, list):
            scalars = all(not isinstance(entry, (dict, list)) for entry in item)
            keep = 60 if scalars else rows
            shown = [shrink(entry, depth + 1, rows, text) for entry in item[:keep]]
            if len(item) > keep:
                shown.append(f"…(共 {len(item)} 项，已省略 {len(item) - keep} 项)")
            return shown
        if isinstance(item, dict):
            return {
                str(key)[:60]: shrink(entry, depth + 1, rows, text)
                for key, entry in list(item.items())[:40]
                if entry not in (None, "", [], {})
            }
        return str(item)[:text]

    for rows, text in ((12, 300), (8, 160), (5, 100), (3, 60), (2, 40)):
        candidate = shrink(value, 0, rows, text)
        if len(json.dumps(candidate, ensure_ascii=False)) <= budget:
            return candidate
    return json.dumps(candidate, ensure_ascii=False)[: budget - 1] + "…"


def summary() -> dict[str, Any]:
    initialize()
    with connect() as conn:
        rows = conn.execute(
            "SELECT kind, origin, status, COUNT(*) AS n FROM invocation_bindings GROUP BY 1, 2, 3"
        ).fetchall()
        covered = conn.execute(
            """SELECT COUNT(DISTINCT c.capability_id) FROM binding_capabilities c
               JOIN invocation_bindings b ON b.binding_id = c.binding_id
               WHERE b.status != 'failed'"""
        ).fetchone()[0]
    leaves = [row for row in ontology_base.load_seed()["capabilities"] if row.get("k")]
    return {
        "bindings": [dict(row) for row in rows],
        "capabilities_with_binding": covered,
        "capabilities_total": len(leaves),
    }
