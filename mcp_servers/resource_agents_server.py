"""MCP tools for review-gated resource expansion workflows."""

import json
import os

from mcp.server.fastmcp import FastMCP
from resource_registry import lifecycle


mcp = FastMCP("bioark-resource-expansion-agents")


@mcp.tool()
def resource_expansion_status() -> str:
    """Get resource candidates, connector review proposals, monitor checks, and graph counts."""
    return json.dumps(lifecycle.lifecycle_overview(), ensure_ascii=False, indent=2)


@mcp.tool()
def discover_resource(
    resource_name: str,
    source_url: str,
    domain_name: str,
    description: str = "",
    license: str = "",
    access_method: str = "",
) -> str:
    """Register a public HTTPS resource candidate for assessment; this does not connect or enable it."""
    result = lifecycle.create_candidate(
        {
            "resource_name": resource_name,
            "source_url": source_url,
            "domain_name": domain_name,
            "description": description,
            "license": license,
            "access_method": access_method,
        }
    )
    return json.dumps(result, ensure_ascii=False)


@mcp.tool()
async def discover_resources_from_gap(gap_description: str, max_candidates: int = 3) -> str:
    """Propose public HTTPS resource candidates for a hard question or capability gap."""
    model = os.getenv("GLOBALBRAIN_OLLAMA_MODEL", "qwen3.5:9b")
    ollama_url = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    result = await lifecycle.discover_from_gap(
        {"gap_description": gap_description, "max_candidates": max_candidates},
        model,
        ollama_url,
    )
    return json.dumps(result, ensure_ascii=False, indent=2)


@mcp.tool()
async def evaluate_resource_candidate(candidate_id: str) -> str:
    """Use the configured local Ollama model to assess one candidate and identify evidence gaps."""
    model = os.getenv("GLOBALBRAIN_OLLAMA_MODEL", "qwen3.5:9b")
    ollama_url = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
    result = await lifecycle.evaluate_candidate(candidate_id, model, ollama_url)
    return json.dumps(result, ensure_ascii=False, indent=2)


@mcp.tool()
def build_connector_scaffold(
    candidate_id: str,
    endpoint: str,
    tool_name: str,
    purpose: str,
    connector_name: str = "",
    strategy: str = "rest_api",
) -> str:
    """Generate a syntax-checked, read-only REST MCP scaffold; never executes or enables generated code."""
    result = lifecycle.build_connector(
        {
            "candidate_id": candidate_id,
            "endpoint": endpoint,
            "tool_name": tool_name,
            "purpose": purpose,
            "connector_name": connector_name or None,
            "strategy": strategy,
        }
    )
    return json.dumps(result, ensure_ascii=False, indent=2)


@mcp.tool()
async def monitor_registered_sources(limit: int = 10) -> str:
    """Check up to 25 registered HTTPS source URLs using bounded HEAD requests only."""
    result = await lifecycle.monitor_resources(limit)
    return json.dumps(result, ensure_ascii=False, indent=2)


@mcp.tool()
def ingest_knowledge_records(payload_json: str) -> str:
    """Persist up to 100 provenance-linked entities, relations, and events from a registered resource."""
    try:
        payload = json.loads(payload_json)
    except json.JSONDecodeError as exc:
        raise ValueError(f"payload_json must be valid JSON: {exc}") from exc
    result = lifecycle.ingest_knowledge(payload)
    return json.dumps(result, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    lifecycle.initialize_schema()
    mcp.run()
