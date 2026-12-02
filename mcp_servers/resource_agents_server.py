"""MCP tools for review-gated resource expansion workflows."""

import json
import os

from mcp.server.fastmcp import FastMCP
from resource_registry import lifecycle
from resource_registry import open_resource_ontology as ontology
from resource_registry import execution_trace


mcp = FastMCP("bioark-resource-expansion-agents")


@mcp.tool()
def resource_expansion_status() -> str:
    """Get resource candidates, connector review proposals, monitor checks, and graph counts."""
    return json.dumps(lifecycle.lifecycle_overview(), ensure_ascii=False, indent=2)


@mcp.tool()
def search_resource_ontology(keyword: str = "", limit: int = 30) -> str:
    """Search the compact resource ontology by entity name and purpose; includes registry verification details."""
    return json.dumps(ontology.search_ontology(keyword, limit), ensure_ascii=False, indent=2)


@mcp.tool()
def find_resources_for_task(task: str, limit: int = 12) -> str:
    """Map a task description to controlled capabilities and list catalogue resources and built-in tools for each.

    Built-in tools with validation_status=verified_callable can be called now; other
    entries are catalogue candidates only. An empty result is a capability gap.
    """
    from resource_registry import ontology_base

    return json.dumps(ontology_base.find_resources_for_task(task, limit), ensure_ascii=False, indent=2)


@mcp.tool()
def list_ontology_capabilities() -> str:
    """List the controlled capability vocabulary with the number of resources per capability."""
    from resource_registry import ontology_base

    return json.dumps(ontology_base.list_capabilities(), ensure_ascii=False, indent=2)


@mcp.tool()
def resources_for_capability(capability: str, limit: int = 20) -> str:
    """List resources for a capability id (for example cap.bio.docking) or exact capability name."""
    from resource_registry import ontology_base

    return json.dumps(
        ontology_base.resources_for_capability(capability, limit), ensure_ascii=False, indent=2
    )


@mcp.tool()
def resources_for_industry(industry: str, limit: int = 20) -> str:
    """List resources serving an industry by GB/T 4754 code (27, C, 276) or name, including sub-industries."""
    from resource_registry import ontology_base

    return json.dumps(
        ontology_base.resources_for_industry(industry, limit), ensure_ascii=False, indent=2
    )


@mcp.tool()
def ontology_update_status() -> str:
    """Report ontology size, the last and next scheduled update, storage use against limits and recent discoveries."""
    from resource_registry import ontology_base, ontology_updater

    return json.dumps(
        {
            "overview": ontology_base.overview(),
            "update": ontology_updater.status(),
            "recent_discoveries": ontology_updater.recent_discoveries(10),
        },
        ensure_ascii=False,
        indent=2,
        default=str,
    )


@mcp.tool()
def find_duplicate_resource(resource_name: str, official_url: str = "") -> str:
    """Check the ontology by canonical name or official URL before adding a resource."""
    match = ontology.find_duplicate(resource_name, official_url)
    return json.dumps({"duplicate": match is not None, "match": match}, ensure_ascii=False, indent=2)


@mcp.tool()
def register_public_resource(payload_json: str) -> str:
    """Register a resource after inspection; ontology stores only its type, name, and purpose."""
    try:
        payload = json.loads(payload_json)
    except json.JSONDecodeError as exc:
        raise ValueError(f"payload_json must be valid JSON: {exc}") from exc
    result = ontology.register_resource(payload)
    return json.dumps(result, ensure_ascii=False, indent=2)


@mcp.tool()
def link_resource_ontology_entities(payload_json: str) -> str:
    """Create one validated ontology relationship such as BELONGS_TO, USES, or ALTERNATIVE_TO."""
    try:
        payload = json.loads(payload_json)
    except json.JSONDecodeError as exc:
        raise ValueError(f"payload_json must be valid JSON: {exc}") from exc
    result = ontology.link_entities(payload)
    return json.dumps(result, ensure_ascii=False, indent=2)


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


@mcp.tool()
def register_causal_relationships(task_id: str, payload_json: str) -> str:
    """Persist evidence-linked causal relationships for this execution task.

    Each relationship requires cause, effect, relation, mechanism, confounders,
    and evidence assessments. Evidence URLs must have been returned by a tool
    during the same task. Confidence is computed by a fixed evidence rubric.
    """
    try:
        payload = json.loads(payload_json)
    except json.JSONDecodeError as exc:
        raise ValueError(f"payload_json must be valid JSON: {exc}") from exc
    relationships = payload.get("relationships") if isinstance(payload, dict) else None
    result = execution_trace.register_causal_relationships(task_id, relationships)
    return json.dumps({"relationships": result}, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    lifecycle.initialize_schema()
    mcp.run()
