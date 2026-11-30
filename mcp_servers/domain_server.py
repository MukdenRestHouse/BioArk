"""One executable MCP server per business-domain configuration.

Run with one of the eight identifiers, for example:
    python -m mcp_servers.domain_server --domain clinical-omics

Each instance exposes its own domain-scoped registry search. Three domains also
wrap an already implemented public-source tool; their results are retrieved at
call time and are not demo data.
"""

from __future__ import annotations

import argparse
import json

from mcp.server.fastmcp import FastMCP

from mcp_servers.domain_catalog import DOMAIN_DEFINITIONS, domain_resources, domain_summary, get_domain


def _read_domain_argument() -> str:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--domain", default="biomedical-knowledge", choices=sorted(DOMAIN_DEFINITIONS))
    args, _ = parser.parse_known_args()
    return args.domain


DOMAIN_ID = _read_domain_argument()
DOMAIN = get_domain(DOMAIN_ID)
mcp = FastMCP(f"global-brain-{DOMAIN_ID}")


def _as_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


@mcp.tool()
def domain_info() -> str:
    """Describe this domain's real registry coverage and currently exposed external tools."""
    return _as_json(domain_summary(DOMAIN_ID))


@mcp.tool()
def list_domain_resources(limit: int = 30) -> str:
    """List real registered resources mapped to this business domain."""
    return _as_json(domain_resources(DOMAIN_ID, limit=limit))


@mcp.tool()
def search_domain_resources(keyword: str, limit: int = 30) -> str:
    """Search real registered resources within this business domain."""
    keyword = (keyword or "").strip()
    if not keyword:
        return _as_json({"error": "keyword must not be empty"})
    return _as_json(domain_resources(DOMAIN_ID, keyword=keyword, limit=limit))


if DOMAIN_ID == "research-drug-discovery":
    from mcp_servers.sample_sources_server import search_europe_pmc

    @mcp.tool()
    async def search_literature(query: str, page_size: int = 5) -> str:
        """Search Europe PMC through the existing live-source implementation."""
        return await search_europe_pmc(query=query, page_size=page_size)


if DOMAIN_ID == "clinical-omics":
    from mcp_servers.sample_sources_server import search_clinical_trials as _search_clinical_trials

    @mcp.tool()
    async def search_clinical_trials(query: str, page_size: int = 5) -> str:
        """Search ClinicalTrials.gov through the existing live-source implementation."""
        return await _search_clinical_trials(query=query, page_size=page_size)


if DOMAIN_ID == "public-environmental-health":
    from mcp_servers.sample_sources_server import get_world_bank_indicator as _get_world_bank_indicator

    @mcp.tool()
    async def get_world_bank_indicator(country: str, indicator: str, date_range: str = "2020:2025") -> str:
        """Fetch a live World Bank indicator for public-health context."""
        return await _get_world_bank_indicator(country=country, indicator=indicator, date_range=date_range)


if __name__ == "__main__":
    mcp.run()
