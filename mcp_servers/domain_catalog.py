"""Shared eight-domain catalog used by domain MCP servers and the web gateway.

The catalog intentionally separates a domain's *registered resources* from
external source tools.  A resource is returned from the SQLite registry only
when it can be joined to a row in ``resource_reflection.xlsx``.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from resource_registry.db import connect


PROJECT_ROOT = Path(__file__).resolve().parents[1]
REFLECTION_WORKBOOK = PROJECT_ROOT / "resource_reflection.xlsx"
REFLECTION_SHEET = "619资源能力映射"


DOMAIN_DEFINITIONS: dict[str, dict[str, Any]] = {
    "biomedical-knowledge": {
        "name": "生物医学知识",
        "capabilities": ("CAP-01",),
        "mcp_servers": ("mcp-biomedical-knowledge",),
        "description": "疾病、药物、靶点、基因、蛋白和通路等实体资源。",
        "external_tools": (),
    },
    "research-drug-discovery": {
        "name": "科研证据与药物发现",
        "capabilities": ("CAP-02", "CAP-03"),
        "mcp_servers": ("mcp-literature-evidence", "mcp-drug-discovery"),
        "description": "医学文献、科研证据和分子发现资源。",
        "external_tools": ("search_literature",),
    },
    "clinical-omics": {
        "name": "临床研究与多组学",
        "capabilities": ("CAP-04", "CAP-05"),
        "mcp_servers": ("mcp-clinical-research", "mcp-omics-bioinformatics"),
        "description": "临床试验、临床数据、基因组和多组学资源。",
        "external_tools": ("search_clinical_trials",),
    },
    "biomanufacturing": {
        "name": "生物制造与合成生物学",
        "capabilities": ("CAP-06",),
        "mcp_servers": ("mcp-biomanufacturing",),
        "description": "生物元件、代谢工程、实验与生物工艺资源。",
        "external_tools": (),
    },
    "public-environmental-health": {
        "name": "公共卫生与健康环境",
        "capabilities": ("CAP-07", "CAP-08"),
        "mcp_servers": ("mcp-public-health", "mcp-environmental-health"),
        "description": "疾病负担、健康统计、环境暴露与健康地理资源。",
        "external_tools": ("get_world_bank_indicator",),
    },
    "health-emergency": {
        "name": "灾害冲突与卫生应急",
        "capabilities": ("CAP-09",),
        "mcp_servers": ("mcp-health-emergency",),
        "description": "灾害、冲突、迁移和卫生应急资源。",
        "external_tools": (),
    },
    "health-policy-industry": {
        "name": "医疗政策监管与生物医药产业",
        "capabilities": ("CAP-10", "CAP-11"),
        "mcp_servers": ("mcp-health-policy", "mcp-biopharma-industry"),
        "description": "卫生政策、药品监管、机构、产业和供应链资源。",
        "external_tools": (),
    },
    "platform-data": {
        "name": "通用智能与数据底座",
        "capabilities": ("CAP-12",),
        "mcp_servers": (
            "mcp-platform-model",
            "mcp-agent-orchestration",
            "mcp-knowledge-platform",
            "mcp-data-platform",
            "mcp-resource-registry",
        ),
        "description": "模型、Agent、数据接入、存储、检索和资源注册底座。",
        "external_tools": (),
    },
}


def get_domain(domain_id: str) -> dict[str, Any]:
    """Return a domain definition or raise a useful error for bad server args."""
    try:
        return DOMAIN_DEFINITIONS[domain_id]
    except KeyError as exc:
        allowed = ", ".join(DOMAIN_DEFINITIONS)
        raise ValueError(f"Unknown domain '{domain_id}'. Allowed: {allowed}") from exc


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


@lru_cache(maxsize=1)
def reflection_rows() -> tuple[dict[str, str], ...]:
    """Read the user-maintained resource-to-capability mapping once per process."""
    if not REFLECTION_WORKBOOK.exists():
        raise FileNotFoundError(f"Missing mapping workbook: {REFLECTION_WORKBOOK}")
    workbook = load_workbook(REFLECTION_WORKBOOK, read_only=True, data_only=True)
    if REFLECTION_SHEET not in workbook.sheetnames:
        raise ValueError(f"Missing sheet '{REFLECTION_SHEET}' in {REFLECTION_WORKBOOK.name}")
    sheet = workbook[REFLECTION_SHEET]
    iterator = sheet.iter_rows(values_only=True)
    headers = [_text(value) for value in next(iterator)]
    rows: list[dict[str, str]] = []
    for values in iterator:
        row = {headers[index]: _text(value) for index, value in enumerate(values) if index < len(headers)}
        if row.get("资源/工具名称"):
            rows.append(row)
    workbook.close()
    return tuple(rows)


@lru_cache(maxsize=1)
def registry_by_name() -> dict[str, dict[str, Any]]:
    """Index actual SQLite registry records by their imported display name."""
    with connect() as conn:
        records = conn.execute(
            """SELECT resource_id, resource_name, source_url, asset_category,
                      function_description, connector_status
               FROM resources"""
        ).fetchall()
    return {record["resource_name"]: dict(record) for record in records}


def _has_capability(value: str, accepted: tuple[str, ...]) -> bool:
    # Current workbook uses one CAP value per row. This also handles future
    # semicolon/comma-separated values without falsely matching CAP-01 in CAP-010.
    values = {part.strip() for part in value.replace("；", ";").replace(",", ";").split(";")}
    return bool(values.intersection(accepted))


def _mapped_rows_for_domain(domain_id: str) -> tuple[dict[str, str], ...]:
    definition = get_domain(domain_id)
    return tuple(
        row
        for row in reflection_rows()
        if _has_capability(row.get("健康业务能力ID", ""), definition["capabilities"])
    )


def domain_resources(domain_id: str, keyword: str = "", limit: int = 30) -> list[dict[str, Any]]:
    """Search registered resources mapped to one of the eight business domains."""
    get_domain(domain_id)
    needle = keyword.casefold().strip()
    resources: list[dict[str, Any]] = []
    registry = registry_by_name()
    for mapped in _mapped_rows_for_domain(domain_id):
        searchable = " ".join(
            mapped.get(column, "")
            for column in ("资源/工具名称", "一级域", "二级模块", "健康业务能力", "建议归属MCP Server")
        ).casefold()
        if needle and needle not in searchable:
            continue
        record = registry.get(mapped["资源/工具名称"])
        resources.append(
            {
                "resource_key": mapped.get("resource_key"),
                "resource_id": record.get("resource_id") if record else None,
                "resource_name": mapped["资源/工具名称"],
                "source_url": (record or {}).get("source_url") or mapped.get("链接（原目录记录）"),
                "asset_category": (record or {}).get("asset_category") or mapped.get("资产类别"),
                "connector_status": (record or {}).get("connector_status", "not_imported"),
                "capability_id": mapped.get("健康业务能力ID"),
                "capability": mapped.get("健康业务能力"),
                "recommended_mcp": mapped.get("建议归属MCP Server"),
                "priority": mapped.get("建设优先级"),
                "recommended_adapter": mapped.get("建议接入适配器"),
                "recommended_access": mapped.get("建议接入方式"),
                "mapping_confidence": mapped.get("映射置信度"),
            }
        )
        if len(resources) >= max(1, min(int(limit), 100)):
            break
    return resources


def domain_summary(domain_id: str) -> dict[str, Any]:
    """Return actual registry coverage for one domain, without claiming connection."""
    definition = get_domain(domain_id)
    mapped_rows = _mapped_rows_for_domain(domain_id)
    registry = registry_by_name()
    return {
        "domain_id": domain_id,
        "domain_name": definition["name"],
        "description": definition["description"],
        "capabilities": list(definition["capabilities"]),
        "planned_mcp_servers": list(definition["mcp_servers"]),
        "external_tools": list(definition["external_tools"]),
        "mapped_resource_count": len(mapped_rows),
        "registered_resource_count": sum(row["资源/工具名称"] in registry for row in mapped_rows),
        "note": "connector_status indicates registry state, not API validation.",
    }
