"""Deterministic taxonomy backfill for the 619-item resource catalogue.

The workbook intentionally left ``resource_type``, ``access_method`` and
``auth_type`` empty.  This module derives them from the *existing* columns
never from guessed API endpoints, and adds an integration grade that says how
a row can actually be used today.  Every derived value keeps a short evidence
string so a reviewer can audit or override it.

The module is intentionally dependency-light (stdlib + openpyxl) so both the
MCP servers and the web gateway can import it.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from openpyxl import load_workbook

from .db import connect

PROJECT_ROOT = Path(__file__).resolve().parents[1]
REFLECTION_WORKBOOK = PROJECT_ROOT / "resource_reflection.xlsx"
REFLECTION_SHEET = "619资源能力映射"
CAPABILITY_SHEET = "领域能力分类"
MCP_SHEET = "领域MCP体系"

# Known live bindings: only tools that really exist in this repository.
# A resource is marked L3 only when its exact catalogue name matches here.
VERIFIED_TOOL_BINDINGS: dict[str, dict[str, str]] = {
    "World Bank Open Data": {
        "server_id": "public-environmental-health",
        "tool_name": "get_world_bank_indicator",
        "note": "指标代码受 sample_sources_server 白名单约束；返回结果需标注年份与来源。",
    },
    "World Bank WITS": {
        "server_id": "public-environmental-health",
        "tool_name": "get_world_bank_indicator",
        "note": "当前仅复用 World Bank 指标工具；WITS 细分接口尚未实现。",
    },
}

API_TOKENS = (
    "REST", "API", "SPARQL", "OGC", "WMS", "WFS", "WMTS", "STAC",
    "GraphQL", "HTTP", "webservice", "OData", "Web/REST", "REST/Python",
)
WEB_TOKENS = ("Web", "门户", "Portal", "网页")
MODEL_TOKENS = ("模型", "权重", "语料", "大模型", "LLM", "Embedding", "基准")
DATA_TOKENS = ("数据", "数据集", "数据库", "统计", "清单", "目录", "图集",
               "档案", "台账", "索引", "观测", "监测", "年报", "调查", "指标")
LIB_TOKENS = ("框架", "库", "SDK", "工具包", "引擎", "扩展", "包", "求解器", "模拟器")
PLATFORM_TOKENS = ("平台", "系统", "门户", "终端", "工具", "软件", "应用", "服务")
STANDARD_TOKENS = ("标准", "规范", "协议", "本体", "分类", "词表", "术语", "规则")
LANGUAGE_TOKENS = (
    "Python", "C++", "C#", "Java", "JavaScript", "TypeScript", "Go", "Rust",
    "Fortran", "Julia", "Swift", "Kotlin", "Scala", "Matlab", "PHP", "Ruby",
    "/C", "R/Python", "SQL",
)

GRADE_LABELS = {
    "L3_verified_live": "已接通真实工具，可在当前系统直接调用（受白名单/参数约束）",
    "L2_api_endpoint_known": "技术栈标明网络 API，但当前无对应工具；需先核验端点、再写适配器并人工批准",
    "L1_installable_library": "库/框架/模型，可本地安装调用，但不作为网络 MCP 工具直接暴露",
    "L0_reference_only": "数据集/标准/平台条目，当前仅作目录检索与能力映射参考",
    "Lx_unknown": "信息不足，需人工核验后才能判断接入方式",
}


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _has_any(haystack: str, tokens: tuple[str, ...]) -> bool:
    lowered = haystack.casefold()
    return any(token.casefold() in lowered for token in tokens)


def classify_row(row: dict[str, Any]) -> dict[str, str]:
    """Derive taxonomy fields from an existing registry row, with evidence."""
    category = _text(row.get("asset_category"))
    tech = _text(row.get("tech_stack"))
    function = _text(row.get("function_description"))
    url = _text(row.get("source_url"))
    combined = " ".join((category, tech, function))

    if _has_any(combined, API_TOKENS):
        resource_type = "api_or_service"
        type_evidence = f"asset_category/tech_stack 命中 API 关键词：{category} / {tech}"
    elif _has_any(combined, STANDARD_TOKENS):
        resource_type = "standard"
        type_evidence = f"资产类别命中标准/协议/本体：{category}"
    elif _has_any(combined, MODEL_TOKENS) and not _has_any(combined, DATA_TOKENS):
        resource_type = "model"
        type_evidence = f"资产类别/功能命中模型或语料：{category}"
    elif _has_any(combined, DATA_TOKENS):
        resource_type = "dataset"
        type_evidence = f"资产类别/功能命中数据类：{category}"
    elif _has_any(combined, LIB_TOKENS):
        resource_type = "library"
        type_evidence = f"资产类别命中框架/库/引擎：{category}"
    elif _has_any(combined, PLATFORM_TOKENS):
        resource_type = "platform"
        type_evidence = f"资产类别命中平台/系统/工具：{category}"
    elif _has_any(tech, LANGUAGE_TOKENS) or "github.com" in url.casefold():
        # Fine-grained categories such as "训练优化"/"气象计算" are still
        # software packages: the tech stack and repository are stronger proof.
        resource_type = "library"
        type_evidence = f"细粒度资产类别但技术栈为编程语言或仓库为真：{tech or url}"
    elif url and url not in ("—", "-"):
        resource_type = "resource"
        type_evidence = f"有对外入口 {url}，但未标明类型，保守记为 resource"
    else:
        resource_type = "unknown"
        type_evidence = "字段不足以确定类型，保留 unknown"

    if _has_any(tech, API_TOKENS):
        access_method = "rest_api"
        access_evidence = f"tech_stack={tech}"
    elif _has_any(tech, WEB_TOKENS) or _has_any(category, WEB_TOKENS):
        access_method = "web_portal"
        access_evidence = f"tech_stack/asset_category={tech or category}"
    elif "github.com" in url.casefold():
        access_method = "source_repository"
        access_evidence = f"source_url={url}"
    elif _has_any(combined, DATA_TOKENS):
        access_method = "file_download"
        access_evidence = f"数据类资产，入口为数据门户：{url or category}"
    else:
        access_method = "unknown"
        access_evidence = "未标明接入方式"

    # Authentication is conservative: only an explicit open licence or a
    # documented public API allows "none"; everything else stays unknown.
    licence = _text(row.get("original_license"))
    if resource_type == "api_or_service" and access_method == "rest_api":
        auth_type = "unknown"
        auth_evidence = "标为 REST API 但未核验是否需要密钥，未知"
    elif _has_any(licence, ("开放", "MIT", "Apache", "BSD", "GPL", "CC0", "CC-BY", "Public")):
        auth_type = "public_license"
        auth_evidence = f"original_license={licence}（许可不等于网络认证）"
    else:
        auth_type = "unknown"
        auth_evidence = "未核验认证方式"

    binding = VERIFIED_TOOL_BINDINGS.get(_text(row.get("resource_name")))
    if binding:
        grade = "L3_verified_live"
        grade_evidence = (
            "已映射到真实工具 "
            f"{binding['server_id']}/{binding['tool_name']}；{binding['note']}"
        )
    elif resource_type == "api_or_service" and access_method == "rest_api":
        grade = "L2_api_endpoint_known"
        grade_evidence = "技术栈为网络 API，但系统未实现对应工具；不得视为已接通"
    elif resource_type in ("library", "model") and access_method in (
        "source_repository", "file_download", "unknown", "rest_api", "web_portal"
    ):
        grade = "L1_installable_library"
        grade_evidence = "开源库/模型条目，可作为本地依赖或实现参考，非现成 MCP 工具"
    elif resource_type in ("dataset", "standard", "platform", "resource"):
        grade = "L0_reference_only"
        grade_evidence = "目录/标准/平台条目，仅用于检索与能力映射，非可调用工具"
    else:
        grade = "Lx_unknown"
        grade_evidence = "不能可靠判断，需人工核验"

    return {
        "resource_type": resource_type,
        "access_method": access_method,
        "auth_type": auth_type,
        "integration_grade": grade,
        "type_evidence": type_evidence,
        "access_evidence": access_evidence,
        "auth_evidence": auth_evidence,
        "grade_evidence": grade_evidence,
    }


def ensure_schema() -> None:
    """Create the taxonomy/capability tables without changing the base schema."""
    with connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS resource_taxonomy (
                resource_id TEXT PRIMARY KEY,
                resource_type TEXT NOT NULL,
                access_method TEXT NOT NULL,
                auth_type TEXT NOT NULL,
                integration_grade TEXT NOT NULL,
                type_evidence TEXT NOT NULL DEFAULT '',
                access_evidence TEXT NOT NULL DEFAULT '',
                auth_evidence TEXT NOT NULL DEFAULT '',
                grade_evidence TEXT NOT NULL DEFAULT '',
                derived_at TEXT NOT NULL,
                manually_overridden INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS resource_capability_map (
                resource_id TEXT,
                resource_key TEXT,
                capability_id TEXT,
                capability_name TEXT,
                health_relevance TEXT,
                suggested_agents TEXT,
                recommended_mcp TEXT,
                priority TEXT,
                recommended_adapter TEXT,
                recommended_access TEXT,
                mapping_confidence TEXT,
                mapping_basis TEXT,
                extension_requirements TEXT,
                source_sheet TEXT NOT NULL,
                PRIMARY KEY (resource_id, capability_id)
            );
            CREATE TABLE IF NOT EXISTS capability_domains (
                capability_id TEXT PRIMARY KEY,
                capability_name TEXT NOT NULL,
                boundary TEXT NOT NULL DEFAULT '',
                agent_roles TEXT NOT NULL DEFAULT '',
                scope TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS planned_mcp_servers (
                mcp_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                responsibility TEXT NOT NULL DEFAULT '',
                capability_ids TEXT NOT NULL DEFAULT '',
                source_types TEXT NOT NULL DEFAULT '',
                adapter_family TEXT NOT NULL DEFAULT '',
                suggested_tools TEXT NOT NULL DEFAULT '',
                governance TEXT NOT NULL DEFAULT '',
                priority TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS idx_taxonomy_grade
                ON resource_taxonomy(integration_grade);
            CREATE INDEX IF NOT EXISTS idx_capmap_capability
                ON resource_capability_map(capability_id);
            CREATE INDEX IF NOT EXISTS idx_capmap_mcp
                ON resource_capability_map(recommended_mcp);
            """
        )


def _sheet_rows(workbook, sheet_name: str) -> list[dict[str, str]]:
    if sheet_name not in workbook.sheetnames:
        return []
    iterator = workbook[sheet_name].iter_rows(values_only=True)
    headers = [_text(value) for value in next(iterator, ())]
    return [
        {headers[i]: _text(value) for i, value in enumerate(row) if i < len(headers)}
        for row in iterator
        if any(cell is not None for cell in row)
    ]


def backfill_classification(*, dry_run: bool = False, force: bool = False) -> dict[str, Any]:
    """Fill the three empty registry columns and the taxonomy table."""
    ensure_schema()
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).isoformat()
    counts: dict[str, int] = {}
    samples: list[dict[str, str]] = []
    with connect() as conn:
        rows = [dict(row) for row in conn.execute("SELECT * FROM resources")]
        for row in rows:
            derived = classify_row(row)
            grade = derived["integration_grade"]
            counts[grade] = counts.get(grade, 0) + 1
            if dry_run:
                continue
            existing = conn.execute(
                "SELECT manually_overridden FROM resource_taxonomy WHERE resource_id = ?",
                (row["resource_id"],),
            ).fetchone()
            if existing and existing["manually_overridden"] and not force:
                continue
            conn.execute(
                """UPDATE resources
                   SET resource_type = ?, access_method = ?, auth_type = ?,
                       verification_note = ?
                   WHERE resource_id = ?""",
                (
                    derived["resource_type"],
                    derived["access_method"],
                    derived["auth_type"],
                    "自动分类回填（依据原表字段，需人工复核；接入等级见 resource_taxonomy）",
                    row["resource_id"],
                ),
            )
            conn.execute(
                """INSERT INTO resource_taxonomy
                   (resource_id, resource_type, access_method, auth_type,
                    integration_grade, type_evidence, access_evidence,
                    auth_evidence, grade_evidence, derived_at, manually_overridden)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                   ON CONFLICT(resource_id) DO UPDATE SET
                    resource_type=excluded.resource_type,
                    access_method=excluded.access_method,
                    auth_type=excluded.auth_type,
                    integration_grade=excluded.integration_grade,
                    type_evidence=excluded.type_evidence,
                    access_evidence=excluded.access_evidence,
                    auth_evidence=excluded.auth_evidence,
                    grade_evidence=excluded.grade_evidence,
                    derived_at=excluded.derived_at""",
                (
                    row["resource_id"],
                    derived["resource_type"],
                    derived["access_method"],
                    derived["auth_type"],
                    grade,
                    derived["type_evidence"],
                    derived["access_evidence"],
                    derived["auth_evidence"],
                    derived["grade_evidence"],
                    now,
                ),
            )
            if grade == "L3_verified_live" and len(samples) < 10:
                samples.append({"resource_name": row["resource_name"], **derived})
    return {
        "total": len(rows),
        "by_grade": counts,
        "dry_run": dry_run,
        "verified_binding_samples": samples,
    }


def load_mapping_workbook(*, dry_run: bool = False) -> dict[str, Any]:
    """Import the user's capability/MCP mapping workbook into queryable tables."""
    ensure_schema()
    if not REFLECTION_WORKBOOK.exists():
        raise FileNotFoundError(f"Missing workbook: {REFLECTION_WORKBOOK}")
    workbook = load_workbook(REFLECTION_WORKBOOK, read_only=True, data_only=True)
    result: dict[str, Any] = {}
    with connect() as conn:
        registry = {
            row["resource_name"]: row["resource_id"]
            for row in conn.execute("SELECT resource_id, resource_name FROM resources")
        }
        mapped = 0
        for row in _sheet_rows(workbook, REFLECTION_SHEET):
            name = row.get("资源/工具名称", "")
            resource_id = registry.get(name)
            if not resource_id:
                continue
            capability_id = row.get("健康业务能力ID", "")
            if not capability_id:
                continue
            mapped += 1
            if dry_run:
                continue
            conn.execute(
                """INSERT INTO resource_capability_map
                   (resource_id, resource_key, capability_id, capability_name,
                    health_relevance, suggested_agents, recommended_mcp, priority,
                    recommended_adapter, recommended_access, mapping_confidence,
                    mapping_basis, extension_requirements, source_sheet)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(resource_id, capability_id) DO UPDATE SET
                    resource_key=excluded.resource_key,
                    capability_name=excluded.capability_name,
                    health_relevance=excluded.health_relevance,
                    suggested_agents=excluded.suggested_agents,
                    recommended_mcp=excluded.recommended_mcp,
                    priority=excluded.priority,
                    recommended_adapter=excluded.recommended_adapter,
                    recommended_access=excluded.recommended_access,
                    mapping_confidence=excluded.mapping_confidence,
                    mapping_basis=excluded.mapping_basis,
                    extension_requirements=excluded.extension_requirements""",
                (
                    resource_id, row.get("resource_key", ""), capability_id,
                    row.get("健康业务能力", ""), row.get("健康相关性", ""),
                    row.get("建议使用该资源的Agent", ""),
                    row.get("建议归属MCP Server", ""), row.get("建设优先级", ""),
                    row.get("建议接入适配器", ""), row.get("建议接入方式", ""),
                    row.get("映射置信度", ""), row.get("映射依据/待核验事项", ""),
                    row.get("扩展接入要求", ""), REFLECTION_SHEET,
                ),
            )
        result["capability_mapping_rows"] = mapped

        capabilities = _sheet_rows(workbook, CAPABILITY_SHEET)
        result["capability_domains"] = len(capabilities)
        for row in capabilities:
            if dry_run:
                continue
            conn.execute(
                """INSERT INTO capability_domains
                   (capability_id, capability_name, boundary, agent_roles, scope)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(capability_id) DO UPDATE SET
                    capability_name=excluded.capability_name,
                    boundary=excluded.boundary, agent_roles=excluded.agent_roles,
                    scope=excluded.scope""",
                (
                    row.get("能力ID", ""), row.get("业务能力域", ""),
                    row.get("能力边界", ""), row.get("主要Agent角色", ""),
                    row.get("能力范围", ""),
                ),
            )

        mcp_rows = _sheet_rows(workbook, MCP_SHEET)
        result["planned_mcp_servers"] = len(mcp_rows)
        for row in mcp_rows:
            if dry_run:
                continue
            conn.execute(
                """INSERT INTO planned_mcp_servers
                   (mcp_id, name, responsibility, capability_ids, source_types,
                    adapter_family, suggested_tools, governance, priority)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(mcp_id) DO UPDATE SET
                    name=excluded.name, responsibility=excluded.responsibility,
                    capability_ids=excluded.capability_ids,
                    source_types=excluded.source_types,
                    adapter_family=excluded.adapter_family,
                    suggested_tools=excluded.suggested_tools,
                    governance=excluded.governance, priority=excluded.priority""",
                (
                    row.get("MCP_ID", ""), row.get("MCP Server名称", ""),
                    row.get("职责边界", ""), row.get("关联能力ID", ""),
                    row.get("资源来源类型", ""), row.get("适配器族", ""),
                    row.get("建议工具接口（示例）", ""),
                    row.get("治理与安全要求", ""), row.get("建设优先级", ""),
                ),
            )
    workbook.close()
    result["dry_run"] = dry_run
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill resource taxonomy from workbook evidence.")
    parser.add_argument("--dry-run", action="store_true", help="report derived values without writing")
    parser.add_argument("--force", action="store_true", help="overwrite manual overrides")
    args = parser.parse_args()
    classification = backfill_classification(dry_run=args.dry_run, force=args.force)
    mapping = load_mapping_workbook(dry_run=args.dry_run)
    print(json.dumps({"classification": classification, "mapping": mapping}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
