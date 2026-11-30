"""Resource Utilisation Bridge MCP.

Turns every one of the 619 catalogue rows into an *actionable* item: what the
system can do with it right now, and what is required to go further.  The
bridge never invents an API or claims that a catalogue entry is connected.  It
reads only the local SQLite registry and the user's mapping workbook data that
was imported by ``resource_registry.taxonomy``.
"""

from __future__ import annotations

import json

from mcp.server.fastmcp import FastMCP

from resource_registry.db import connect
from resource_registry.taxonomy import GRADE_LABELS, VERIFIED_TOOL_BINDINGS

mcp = FastMCP("global-brain-resource-bridge")


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


def _clamp(value, low, high):
    return max(low, min(int(value), high))


def _action_plan(row: dict, grade: str, capabilities: list[dict]) -> dict:
    name = row["resource_name"]
    binding = VERIFIED_TOOL_BINDINGS.get(name)
    base = {
        "resource_id": row["resource_id"],
        "resource_name": name,
        "grade": grade,
        "grade_meaning": GRADE_LABELS.get(grade, "未知等级"),
        "capabilities": [item["capability_id"] for item in capabilities],
        "recommended_agents": sorted({
            agent.strip()
            for item in capabilities
            for agent in (item.get("suggested_agents") or "").split("；")
            if agent.strip()
        }),
    }
    if binding and grade == "L3_verified_live":
        return {
            **base,
            "can_call_now": True,
            "action": "可直接调用已登记的真实 MCP 工具",
            "server_id": binding["server_id"],
            "tool_name": binding["tool_name"],
            "constraints": binding["note"],
            "next_step": f"通过 {binding['server_id']} 服务的 {binding['tool_name']} 工具调用；"
                         "调用后保留来源、时间与白名单约束说明。",
        }
    if grade == "L2_api_endpoint_known":
        return {
            **base,
            "can_call_now": False,
            "action": "网络 API 候选，但当前无对应工具",
            "source_url": row["source_url"],
            "next_step": "先核验官方端点与许可，再用资源自治 MCP 的 discover_resources_from_gap "
                         "或 evaluate_resource_candidate 进入评估→脚手架→人工审批流程；"
                         "审批前不得把该条目当作已接通数据源。",
        }
    if grade == "L1_installable_library":
        return {
            **base,
            "can_call_now": False,
            "action": "开源库/模型，可在本地安装后作为实现依赖",
            "source_url": row["source_url"],
            "tech_stack": row["tech_stack"],
            "next_step": "按官方仓库安装到 Python 环境后在本地代码/适配器中使用；"
                         "若需长期复用，可按可复用 Agent 流程提案，但不得执行仓库中的任意安装脚本。",
        }
    if grade == "L0_reference_only":
        return {
            **base,
            "can_call_now": False,
            "action": "目录/标准/平台条目，当前仅作检索与能力映射参考",
            "source_url": row["source_url"],
            "next_step": "用于回答'有哪些资源/某能力涉及哪些工具'类问题；"
                         "若需要实时数据，请走资源自治流程提出新候选，不要引用目录条目作为事实证据。",
        }
    return {
        **base,
        "can_call_now": False,
        "action": "信息不足，需人工核验",
        "source_url": row["source_url"],
        "next_step": "先确认资源类型、官方入口、许可与认证方式，再决定接入路径。",
    }


@mcp.tool()
def resource_action_plan(resource_id: str = "", resource_name: str = "") -> str:
    """Return the concrete next action for one resource, based on its integration grade."""
    with connect() as conn:
        if resource_id:
            row = conn.execute("SELECT * FROM resources WHERE resource_id = ?", (resource_id,)).fetchone()
        elif resource_name:
            matches = conn.execute("SELECT * FROM resources WHERE resource_name = ?", (resource_name.strip(),)).fetchall()
            row = matches[0] if matches else None
            if len(matches) > 1:
                return _json({"error": "resource_name is ambiguous; use resource_id", "matches": [
                    {"resource_id": m["resource_id"], "domain_code": m["domain_code"]} for m in matches
                ]})
        else:
            return _json({"error": "provide resource_id or resource_name"})
        if not row:
            return _json({"error": "resource not found"})
        grade_row = conn.execute(
            "SELECT integration_grade FROM resource_taxonomy WHERE resource_id = ?", (row["resource_id"],)
        ).fetchone()
        capabilities = [dict(c) for c in conn.execute(
            "SELECT * FROM resource_capability_map WHERE resource_id = ?", (row["resource_id"],)
        ).fetchall()]
    grade = grade_row["integration_grade"] if grade_row else "Lx_unknown"
    return _json(_action_plan(dict(row), grade, capabilities))


@mcp.tool()
def list_api_candidates(limit: int = 50) -> str:
    """List catalogue entries marked as network API candidates awaiting adapter validation."""
    limit = _clamp(limit, 1, 200)
    with connect() as conn:
        rows = conn.execute(
            """SELECT r.resource_id, r.resource_name, r.domain_code, r.source_url,
                      r.tech_stack, m.recommended_mcp, m.capability_id, m.priority
               FROM resource_taxonomy t
               JOIN resources r ON r.resource_id = t.resource_id
               LEFT JOIN resource_capability_map m ON m.resource_id = r.resource_id
               WHERE t.integration_grade = 'L2_api_endpoint_known'
               ORDER BY r.domain_code, r.resource_name LIMIT ?""",
            (limit,),
        ).fetchall()
    return _json({"count": len(rows), "note": "候选不等于已接通；Endpoint 与许可仍需核验。",
                  "results": [dict(row) for row in rows]})


@mcp.tool()
def list_installable_libraries(limit: int = 50, keyword: str = "") -> str:
    """List catalogue entries that are installable libraries/models rather than network APIs."""
    limit = _clamp(limit, 1, 200)
    sql = """SELECT r.resource_id, r.resource_name, r.tech_stack, r.source_url,
                    r.function_description, t.resource_type, m.capability_id
             FROM resource_taxonomy t
             JOIN resources r ON r.resource_id = t.resource_id
             LEFT JOIN resource_capability_map m ON m.resource_id = r.resource_id
             WHERE t.integration_grade = 'L1_installable_library'"""
    params: list[object] = []
    if keyword:
        sql += " AND (r.resource_name LIKE ? OR COALESCE(r.function_description,'') LIKE ? OR COALESCE(r.tech_stack,'') LIKE ?)"
        params.extend([f"%{keyword.strip()}%"] * 3)
    sql += " ORDER BY r.resource_name LIMIT ?"
    params.append(limit)
    with connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return _json({"count": len(rows), "results": [dict(row) for row in rows]})


@mcp.tool()
def find_resources_for_task(task_description: str, limit: int = 20) -> str:
    """Recommend catalogue resources for a natural-language task, ranked by usefulness."""
    text = (task_description or "").strip()
    if not text:
        return _json({"error": "task_description must not be empty"})
    limit = _clamp(limit, 1, 100)
    # Deterministic scoring: Chinese text has no spaces, so build character
    # bigrams plus ASCII words. Generic tokens such as "API" carry low weight.
    normalized = text.replace("，", " ").replace(",", " ").replace("、", " ")
    words = [token for token in normalized.split() if len(token) >= 2]
    keywords: list[str] = []
    for token in words:
        if any("\u4e00" <= char <= "\u9fff" for char in token):
            if len(token) <= 4:
                keywords.append(token)
            else:
                keywords.extend(token[index:index + 2] for index in range(len(token) - 1))
        else:
            keywords.append(token)
    keywords = list(dict.fromkeys(keywords))
    with connect() as conn:
        rows = [dict(r) for r in conn.execute(
            """SELECT r.resource_id, r.resource_name, r.domain_code, r.module_name,
                      r.function_description, r.source_url, r.tech_stack,
                      t.resource_type, t.integration_grade,
                      COUNT(m.capability_id) AS capability_count
               FROM resources r
               JOIN resource_taxonomy t ON t.resource_id = r.resource_id
               LEFT JOIN resource_capability_map m ON m.resource_id = r.resource_id
               GROUP BY r.resource_id"""
        ).fetchall()]
    grade_rank = {"L3_verified_live": 4, "L2_api_endpoint_known": 3,
                  "L1_installable_library": 2, "L0_reference_only": 1, "Lx_unknown": 0}
    generic_tokens = {"api", "rest", "web", "数据", "工具", "平台", "服务", "开放", "查询", "分析"}
    scored = []
    for row in rows:
        name = (row["resource_name"] or "").casefold()
        haystack = f"{name} {row['function_description'] or ''} {row['tech_stack'] or ''} {row['module_name'] or ''}".casefold()
        hits = 0
        for token in keywords:
            lowered = token.casefold()
            if lowered not in haystack:
                continue
            weight = 1 if lowered in generic_tokens else 4
            if lowered in name:
                weight += 4
            hits += weight
        if not hits:
            continue
        score = hits * 3 + grade_rank.get(row["integration_grade"], 0) + min(row["capability_count"], 5)
        scored.append((score, row))
    scored.sort(key=lambda item: (-item[0], item[1]["resource_name"]))
    return _json({
        "task": text,
        "keywords": keywords,
        "count": min(len(scored), limit),
        "caveat": "目录相关性建议，不是事实证据；调用可行性请再看 resource_action_plan。",
        "results": [
            {"score": score, **row} for score, row in scored[:limit]
        ],
    })


@mcp.tool()
def export_resource_catalog(grade: str = "", limit: int = 200) -> str:
    """Export a compact, structured view of the catalogue for external clients."""
    limit = _clamp(limit, 1, 619)
    sql = """SELECT r.resource_id, r.domain_code, r.domain_name, r.module_code, module_name,
                    r.resource_name, r.asset_category, r.function_description, r.tech_stack,
                    r.original_license, r.source_url, t.resource_type, t.access_method,
                    t.auth_type, t.integration_grade, m.capability_id, m.recommended_mcp,
                    m.priority
             FROM resources r
             JOIN resource_taxonomy t ON t.resource_id = r.resource_id
             LEFT JOIN resource_capability_map m ON m.resource_id = r.resource_id
             WHERE 1=1"""
    params: list[object] = []
    if grade:
        sql += " AND t.integration_grade = ?"
        params.append(grade)
    sql += " ORDER BY r.domain_code, r.resource_name LIMIT ?"
    params.append(limit)
    with connect() as conn:
        rows = conn.execute(sql, params).fetchall()
    return _json({"count": len(rows), "grade_filter": grade,
                  "note": "导出为只读结构化数据；连接器状态以注册中心为准。",
                  "resources": [dict(row) for row in rows]})


@mcp.tool()
def resource_neighbors(resource_id: str, limit: int = 20) -> str:
    """Find other resources in the same module with the same integration grade."""
    limit = _clamp(limit, 1, 100)
    with connect() as conn:
        target = conn.execute(
            """SELECT r.module_code, r.domain_code, t.integration_grade
               FROM resources r JOIN resource_taxonomy t ON t.resource_id = r.resource_id
               WHERE r.resource_id = ?""",
            (resource_id,),
        ).fetchone()
        if not target:
            return _json({"error": "resource not found"})
        rows = conn.execute(
            """SELECT r.resource_id, r.resource_name, r.function_description,
                      r.source_url, t.integration_grade
               FROM resources r JOIN resource_taxonomy t ON t.resource_id = r.resource_id
               WHERE r.resource_id != ? AND r.module_code = ? AND t.integration_grade = ?
               ORDER BY r.resource_name LIMIT ?""",
            (resource_id, target["module_code"], target["integration_grade"], limit),
        ).fetchall()
    return _json({"resource_id": resource_id, "module_code": target["module_code"],
                  "integration_grade": target["integration_grade"],
                  "count": len(rows), "results": [dict(row) for row in rows]})


if __name__ == "__main__":
    mcp.run()
