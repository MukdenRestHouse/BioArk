"""Resource Registry MCP tools.

The original four tools are kept for compatibility.  The additional tools make
the 619 catalogue rows useful even when they are not callable APIs: taxonomy
filters, callability diagnosis, capability/MCP mapping and coverage reports.
"""

import json

from mcp.server.fastmcp import FastMCP
from resource_registry.db import connect
from resource_registry.taxonomy import GRADE_LABELS, VERIFIED_TOOL_BINDINGS

mcp = FastMCP("global-brain-resource-registry")


def _json(rows):
    if rows is None:
        value = None
    elif isinstance(rows, list):
        value = [dict(row) for row in rows]
    else:
        value = dict(rows)
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


def _clamp(value, low, high):
    return max(low, min(int(value), high))


@mcp.tool()
def list_resources(domain_code: str = "", module_code: str = "", status: str = "", limit: int = 50) -> str:
    """List registered resources with optional domain, module, and connector-status filters."""
    limit = max(1, min(int(limit), 200))
    sql = "SELECT resource_id,domain_code,domain_name,module_code,module_name,resource_name,asset_category, function_description,source_url,connector_status FROM resources WHERE 1=1"
    params = []
    for column, value in (("domain_code", domain_code), ("module_code", module_code), ("connector_status", status)):
        if value:
            sql += f" AND {column} = ?"
            params.append(value)
    sql += " ORDER BY domain_code,module_code,resource_name LIMIT ?"
    params.append(limit)
    with connect() as conn:
        return _json(conn.execute(sql, params).fetchall())


@mcp.tool()
def search_resources(keyword: str, limit: int = 30) -> str:
    """Search resources by name, function, domain, module, type, or technology."""
    keyword = (keyword or "").strip()
    if not keyword:
        return "请提供非空搜索关键词。"
    limit = max(1, min(int(limit), 100))
    pattern = f"%{keyword}%"
    with connect() as conn:
        rows = conn.execute("""SELECT resource_id,domain_code,domain_name,module_code,module_name,resource_name,asset_category,function_description,tech_stack,resource_type,source_url,connector_status FROM resources WHERE resource_name LIKE ? OR COALESCE(function_description,'') LIKE ? OR COALESCE(domain_name,'') LIKE ? OR COALESCE(module_name,'') LIKE ? OR COALESCE(asset_category,'') LIKE ? OR COALESCE(resource_type,'') LIKE ? OR COALESCE(tech_stack,'') LIKE ? ORDER BY domain_code,module_code,resource_name LIMIT ?""", [pattern] * 7 + [limit]).fetchall()
    return _json(rows)


@mcp.tool()
def get_resource(resource_id: str) -> str:
    """Get one complete registry record, including the original workbook metadata."""
    with connect() as conn:
        row = conn.execute("SELECT * FROM resources WHERE resource_id = ?", (resource_id,)).fetchone()
    return _json(row) if row else _json({"error": "resource_id not found", "resource_id": resource_id})


@mcp.tool()
def resource_status_summary() -> str:
    """Summarize registry coverage by connector status and first-level domain."""
    with connect() as conn:
        statuses = conn.execute("SELECT connector_status AS status, COUNT(*) AS count FROM resources GROUP BY connector_status ORDER BY count DESC").fetchall()
        domains = conn.execute("SELECT domain_code,domain_name,COUNT(*) AS count FROM resources GROUP BY domain_code,domain_name ORDER BY domain_code").fetchall()
        total = conn.execute("SELECT COUNT(*) FROM resources").fetchone()[0]
    return _json({"total": total, "by_status": [dict(r) for r in statuses], "by_domain": [dict(r) for r in domains]})


@mcp.tool()
def search_resources_by_taxonomy(
    resource_type: str = "",
    access_method: str = "",
    auth_type: str = "",
    integration_grade: str = "",
    keyword: str = "",
    limit: int = 50,
) -> str:
    """Filter the catalogue by derived taxonomy fields (api_or_service, L2_api_endpoint_known, rest_api, ...)."""
    limit = _clamp(limit, 1, 200)
    sql = """SELECT r.resource_id, r.resource_name, r.domain_code, r.module_name,
                    r.asset_category, r.tech_stack, r.source_url,
                    t.resource_type, t.access_method, t.auth_type, t.integration_grade
             FROM resources r JOIN resource_taxonomy t ON t.resource_id = r.resource_id
             WHERE 1=1"""
    params: list[object] = []
    for column, value in (
        ("t.resource_type", resource_type),
        ("t.access_method", access_method),
        ("t.auth_type", auth_type),
        ("t.integration_grade", integration_grade),
    ):
        if value:
            sql += f" AND {column} = ?"
            params.append(value)
    if keyword:
        sql += " AND (r.resource_name LIKE ? OR COALESCE(r.function_description,'') LIKE ? OR COALESCE(r.tech_stack,'') LIKE ?)"
        pattern = f"%{keyword.strip()}%"
        params.extend([pattern] * 3)
    sql += " ORDER BY t.integration_grade DESC, r.domain_code, r.resource_name LIMIT ?"
    params.append(limit)
    with connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return _json({"filters": {
        "resource_type": resource_type, "access_method": access_method,
        "auth_type": auth_type, "integration_grade": integration_grade,
        "keyword": keyword,
    }, "count": len(rows), "results": [dict(row) for row in rows]})


@mcp.tool()
def resource_callability(resource_id: str = "", resource_name: str = "") -> str:
    """Diagnose how one resource can be used today, with evidence and limits."""
    with connect() as conn:
        if resource_id:
            row = conn.execute("SELECT * FROM resources WHERE resource_id = ?", (resource_id,)).fetchone()
        elif resource_name:
            rows = conn.execute("SELECT * FROM resources WHERE resource_name = ?", (resource_name.strip(),)).fetchall()
            row = rows[0] if rows else None
        else:
            return _json({"error": "provide resource_id or resource_name"})
        if not row:
            return _json({"error": "resource not found", "resource_id": resource_id, "resource_name": resource_name})
        tax = conn.execute("SELECT * FROM resource_taxonomy WHERE resource_id = ?", (row["resource_id"],)).fetchone()
        capabilities = [dict(r) for r in conn.execute(
            """SELECT capability_id, capability_name, health_relevance,
                      suggested_agents, recommended_mcp, priority, mapping_confidence
               FROM resource_capability_map WHERE resource_id = ? ORDER BY capability_id""",
            (row["resource_id"],),
        ).fetchall()]
    tax = dict(tax) if tax else {}
    grade = tax.get("integration_grade", "Lx_unknown")
    binding = VERIFIED_TOOL_BINDINGS.get(row["resource_name"])
    return _json({
        "resource_id": row["resource_id"],
        "resource_name": row["resource_name"],
        "domain": f"{row['domain_code']} {row['domain_name']}".strip(),
        "module": row["module_name"],
        "function": row["function_description"],
        "source_url": row["source_url"],
        "taxonomy": {
            "resource_type": tax.get("resource_type"),
            "access_method": tax.get("access_method"),
            "auth_type": tax.get("auth_type"),
            "integration_grade": grade,
            "grade_meaning": GRADE_LABELS.get(grade, "未知等级"),
            "evidence": {
                "type": tax.get("type_evidence"),
                "access": tax.get("access_evidence"),
                "auth": tax.get("auth_evidence"),
                "grade": tax.get("grade_evidence"),
            },
        },
        "verified_tool_binding": binding,
        "capability_mapping": capabilities,
        "caveat": "目录登记不等于 API 接通；只有 L3 且工具实际调用成功才可作为事实数据来源。",
    })


@mcp.tool()
def list_integration_grades() -> str:
    """Explain the resource integration grades and their current counts."""
    with connect() as conn:
        rows = conn.execute(
            "SELECT integration_grade, COUNT(*) AS count FROM resource_taxonomy GROUP BY integration_grade ORDER BY integration_grade"
        ).fetchall()
    return _json({
        "grades": [
            {"grade": row["integration_grade"], "count": row["count"],
             "meaning": GRADE_LABELS.get(row["integration_grade"], "未知等级")}
            for row in rows
        ],
        "note": "分级来自原表字段的确定性推断，供分诊使用；不代表已完成技术核验。",
    })


@mcp.tool()
def capability_catalog(keyword: str = "", limit: int = 30) -> str:
    """Browse the twelve health capability domains from the mapping workbook."""
    limit = _clamp(limit, 1, 50)
    sql = "SELECT * FROM capability_domains WHERE 1=1"
    params: list[object] = []
    if keyword:
        sql += " AND (capability_id LIKE ? OR capability_name LIKE ? OR scope LIKE ? OR agent_roles LIKE ?)"
        pattern = f"%{keyword.strip()}%"
        params.extend([pattern] * 4)
    sql += " ORDER BY capability_id LIMIT ?"
    params.append(limit)
    with connect() as conn:
        rows = conn.execute(sql, params).fetchall()
        counts = {row["capability_id"]: row["count"] for row in conn.execute(
            "SELECT capability_id, COUNT(*) AS count FROM resource_capability_map GROUP BY capability_id"
        ).fetchall()}
    return _json({"count": len(rows), "capabilities": [
        {**dict(row), "mapped_resource_count": counts.get(row["capability_id"], 0)} for row in rows
    ]})


@mcp.tool()
def resources_for_capability(capability_id: str, grade: str = "", limit: int = 40) -> str:
    """List catalogue resources mapped to one capability, optionally by integration grade."""
    limit = _clamp(limit, 1, 200)
    sql = """SELECT r.resource_id, r.resource_name, r.domain_code, r.source_url,
                    m.capability_name, m.health_relevance, m.priority, m.recommended_mcp,
                    m.recommended_adapter, m.mapping_confidence,
                    t.resource_type, t.access_method, t.integration_grade
             FROM resource_capability_map m
             JOIN resources r ON r.resource_id = m.resource_id
             LEFT JOIN resource_taxonomy t ON t.resource_id = r.resource_id
             WHERE m.capability_id = ?"""
    params: list[object] = [capability_id.strip().upper()]
    if grade:
        sql += " AND t.integration_grade = ?"
        params.append(grade)
    sql += " ORDER BY m.priority, r.resource_name LIMIT ?"
    params.append(limit)
    with connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return _json({"capability_id": capability_id, "grade_filter": grade,
                  "count": len(rows), "results": [dict(row) for row in rows]})


@mcp.tool()
def planned_mcp_catalog(keyword: str = "", limit: int = 30) -> str:
    """Browse the planned MCP servers described in the user's mapping workbook."""
    limit = _clamp(limit, 1, 60)
    sql = "SELECT * FROM planned_mcp_servers WHERE 1=1"
    params: list[object] = []
    if keyword:
        sql += " AND (mcp_id LIKE ? OR name LIKE ? OR responsibility LIKE ? OR capability_ids LIKE ?)"
        pattern = f"%{keyword.strip()}%"
        params.extend([pattern] * 4)
    sql += " ORDER BY priority, mcp_id LIMIT ?"
    params.append(limit)
    with connect() as conn:
        rows = conn.execute(sql, params).fetchall()
        counts = {row["recommended_mcp"]: row["count"] for row in conn.execute(
            """SELECT recommended_mcp, COUNT(DISTINCT resource_id) AS count
               FROM resource_capability_map WHERE recommended_mcp != '' GROUP BY recommended_mcp"""
        ).fetchall()}
    return _json({"count": len(rows), "mcp_servers": [
        {**dict(row), "mapped_resource_count": counts.get(row["mcp_id"], 0)} for row in rows
    ]})


@mcp.tool()
def resources_for_planned_mcp(mcp_id: str, limit: int = 50) -> str:
    """List catalogue resources that the mapping workbook assigns to a planned MCP server."""
    limit = _clamp(limit, 1, 200)
    with connect() as conn:
        rows = conn.execute(
            """SELECT r.resource_id, r.resource_name, r.domain_code, r.source_url,
                      m.capability_id, m.priority, m.recommended_adapter,
                      m.recommended_access, m.mapping_confidence, t.integration_grade
               FROM resource_capability_map m
               JOIN resources r ON r.resource_id = m.resource_id
               LEFT JOIN resource_taxonomy t ON t.resource_id = r.resource_id
               WHERE m.recommended_mcp = ?
               ORDER BY r.resource_name LIMIT ?""",
            (mcp_id.strip(), limit),
        ).fetchall()
    return _json({"mcp_id": mcp_id, "count": len(rows), "results": [dict(row) for row in rows]})


@mcp.tool()
def resource_coverage_report() -> str:
    """Report how the 619-item catalogue is currently consumed, without overstating readiness."""
    with connect() as conn:
        total = conn.execute("SELECT COUNT(*) FROM resources").fetchone()[0]
        grades = {row["integration_grade"]: row["count"] for row in conn.execute(
            "SELECT integration_grade, COUNT(*) AS count FROM resource_taxonomy GROUP BY integration_grade"
        ).fetchall()}
        types = {row["resource_type"]: row["count"] for row in conn.execute(
            "SELECT resource_type, COUNT(*) AS count FROM resource_taxonomy GROUP BY resource_type"
        ).fetchall()}
        mapped = conn.execute("SELECT COUNT(DISTINCT resource_id) FROM resource_capability_map").fetchone()[0]
        capabilities = conn.execute("SELECT COUNT(*) FROM capability_domains").fetchone()[0]
        planned = conn.execute("SELECT COUNT(*) FROM planned_mcp_servers").fetchone()[0]
        api_candidates = conn.execute(
            "SELECT COUNT(*) FROM resource_taxonomy WHERE integration_grade = 'L2_api_endpoint_known'"
        ).fetchone()[0]
    return _json({
        "catalogue_total": total,
        "integration_grades": grades,
        "resource_types": types,
        "capability_mapped_resources": mapped,
        "capability_domains": capabilities,
        "planned_mcp_servers_in_workbook": planned,
        "api_candidates_awaiting_adapter": api_candidates,
        "live_bindings": [
            {"resource_name": name, **binding} for name, binding in VERIFIED_TOOL_BINDINGS.items()
        ],
        "honest_summary": (
            "619 条资源均已被分类并可检索，其中仅 2 条映射到真实工具；"
            "61 条标为网络 API 候选但仍需端点核验与人工批准；其余为可安装库或参考条目。"
        ),
    })


if __name__ == "__main__":
    mcp.run()
