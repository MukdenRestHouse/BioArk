import json
import re
from datetime import datetime, timezone
import httpx
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("global-brain-sample-data-sources")
TIMEOUT = 30.0

def _provenance(source_id, source_version, url):
    return {
        "source_id": source_id,
        "source_version": source_version,
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "source_url": url,
    }

@mcp.tool()
async def search_europe_pmc(query: str, page_size: int = 5) -> str:
    """Search Europe PMC literature records. Returns source metadata and abstracts when available."""
    page_size = max(1, min(int(page_size), 20))
    url = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
    params = {"query": query, "format": "json", "pageSize": page_size, "resultType": "core"}
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        response = await client.get(url, params=params)
        response.raise_for_status()
        data = response.json()
    results = []
    for item in data.get("resultList", {}).get("result", []):
        results.append({
            "title": item.get("title"),
            "authorString": item.get("authorString"),
            "pubYear": item.get("pubYear"),
            "journalTitle": item.get("journalTitle"),
            "doi": item.get("doi"),
            "pmid": item.get("pmid"),
            "abstractText": item.get("abstractText"),
            "source": "Europe PMC",
            "source_url": f"https://europepmc.org/article/MED/{item.get('pmid')}" if item.get("pmid") else None
        })
    return json.dumps({"query": query, "count": len(results), "provenance": _provenance("europe_pmc", "REST search API", url), "results": results}, ensure_ascii=False, indent=2)

@mcp.tool()
async def search_clinical_trials(query: str, page_size: int = 5) -> str:
    """Search ClinicalTrials.gov study records."""
    page_size = max(1, min(int(page_size), 20))
    url = "https://clinicaltrials.gov/api/v2/studies"
    params = {"query.term": query, "pageSize": page_size, "format": "json"}
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        response = await client.get(url, params=params)
        response.raise_for_status()
        data = response.json()
    results = []
    for study in data.get("studies", []):
        protocol = study.get("protocolSection", {})
        ident = protocol.get("identificationModule", {})
        status = protocol.get("statusModule", {})
        design = protocol.get("designModule", {})
        results.append({
            "nctId": ident.get("nctId"),
            "title": ident.get("briefTitle"),
            "overallStatus": status.get("overallStatus"),
            "studyType": design.get("studyType"),
            "source": "ClinicalTrials.gov",
            "source_url": f"https://clinicaltrials.gov/study/{ident.get('nctId')}" if ident.get("nctId") else None
        })
    return json.dumps({"query": query, "count": len(results), "provenance": _provenance("clinicaltrials_gov", "API v2", url), "results": results}, ensure_ascii=False, indent=2)

@mcp.tool()
async def get_world_bank_indicator(country: str, indicator: str, date_range: str = "2020:2025") -> str:
    """Fetch a World Bank indicator. country accepts ISO-2/ISO-3 code or country slug; indicator is e.g. SP.POP.TOTL."""
    date_match = re.fullmatch(r"(\d{4})[:-](\d{4})", date_range.strip())
    if not date_match:
        raise ValueError("date_range must use YYYY:YYYY or YYYY-YYYY format")
    start_year, end_year = date_match.groups()
    if start_year > end_year:
        raise ValueError("date_range start year must not exceed end year")
    date_range = f"{start_year}:{end_year}"
    url = f"https://api.worldbank.org/v2/country/{country}/indicator/{indicator}"
    params = {"format": "json", "per_page": 2000, "date": date_range}
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        response = await client.get(url, params=params)
        response.raise_for_status()
        data = response.json()
    if not isinstance(data, list) or len(data) < 2:
        raise RuntimeError(
            "Unexpected World Bank response: " + json.dumps(data, ensure_ascii=False)
        )
    rows = []
    for item in data[1] or []:
        rows.append({
            "country": item.get("country", {}).get("value"),
            "countryiso3code": item.get("countryiso3code"),
            "indicator": item.get("indicator", {}).get("value"),
            "date": item.get("date"),
            "value": item.get("value"),
            "source": "World Bank",
            "source_url": url
        })
    return json.dumps({"country": country, "indicator": indicator, "provenance": _provenance("world_bank", "API v2", url), "results": rows}, ensure_ascii=False, indent=2)

if __name__ == "__main__":
    mcp.run()
