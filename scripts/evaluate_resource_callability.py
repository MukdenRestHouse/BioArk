"""Build a row-level MCP callability and integration-readiness report.

URL reachability is kept separate from API callability: a reachable landing page
does not prove an API exists, is licensed for use, or provides model-ready data.
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from mcp_servers.domain_catalog import DOMAIN_DEFINITIONS, reflection_rows
from resource_registry.db import connect


CLASSIFICATION_REPORT = PROJECT_ROOT / "reports" / "resource_classification_final_20261110_142956.csv"
ONBOARDING_REPORT = PROJECT_ROOT / "reports" / "resource_onboarding_ledger.csv"
URL_AUDIT_REPORT = PROJECT_ROOT / "reports" / "resource_url_audit.csv"
REPORT_DIR = PROJECT_ROOT / "reports"

LIVE_RESOURCE_ADAPTERS = {
    "World Bank Open Data": "get_world_bank_indicator",
    "World Bank Population Estimates": "get_world_bank_indicator",
}

CSV_FIELDS = [
    "resource_id",
    "resource_key",
    "resource_name",
    "domain_code",
    "domain_name",
    "module_code",
    "module_name",
    "capability_id",
    "mcp_domain_id",
    "mcp_domain_name",
    "recommended_mcp",
    "resource_category",
    "resource_type",
    "asset_category",
    "function_description",
    "tech_stack",
    "original_license",
    "access_method",
    "adapter_type",
    "auth_type",
    "license",
    "priority",
    "classification_confidence",
    "source_url",
    "url_audit_status",
    "url_audit_http_status",
    "url_audit_checked_at",
    "url_audit_is_stale",
    "registry_metadata_searchable_via_mcp",
    "underlying_resource_api_connected_via_mcp",
    "mcp_adapter_status",
    "implemented_tool",
    "recommended_next_step",
    "model_answer_gain_status",
]


def _read_csv(path: Path) -> list[dict[str, str]]:
    try:
        with path.open(encoding="utf-8-sig", newline="") as file:
            return list(csv.DictReader(file))
    except FileNotFoundError as exc:
        raise RuntimeError(f"Required assessment input is missing: {path}") from exc


def _mapping_key(resource_name: str, domain_code: str, module_code: str) -> tuple[str, str, str]:
    return (
        (resource_name or "").strip().casefold(),
        (domain_code or "").strip().casefold(),
        (module_code or "").strip().casefold(),
    )


def _read_registry() -> list[dict[str, Any]]:
    with connect() as connection:
        return [
            dict(row)
            for row in connection.execute(
                """SELECT resource_id, domain_code, domain_name, module_code, module_name,
                          resource_name, asset_category, function_description, tech_stack,
                          original_license, source_url
                   FROM resources
                   ORDER BY resource_id"""
            )
        ]


def _domain_for_capability(capability_id: str) -> tuple[str, str]:
    matching = [
        (domain_id, definition["name"])
        for domain_id, definition in DOMAIN_DEFINITIONS.items()
        if capability_id in definition["capabilities"]
    ]
    if len(matching) != 1:
        raise RuntimeError(
            f"Capability {capability_id!r} maps to {len(matching)} MCP domains; "
            "review DOMAIN_DEFINITIONS before generating the report."
        )
    return matching[0]


def _integration_recommendation(classification: dict[str, str], url_status: str) -> str:
    adapter = classification.get("adapter_type", "")
    access = classification.get("access_method", "")
    if access == "missing_link" or url_status == "missing_or_invalid_url":
        return "补充并人工核验官方资源入口、维护方、许可与实际数据获取方式。"
    if adapter == "http_api_adapter":
        return "核验官方 API 文档、鉴权、限额和许可；定义参数/分页/错误 Schema 后实现只读 MCP 查询。"
    if adapter in {"dataset_adapter", "dataset_or_database_adapter"}:
        return "核验下载/API 格式、版本、许可和更新周期；实现可追溯的数据集/数据库查询工具。"
    if adapter in {"repository_adapter", "python_sdk_or_process_adapter"}:
        return "确认可安装版本、许可和运行依赖；用隔离、限时的 SDK/CLI MCP 适配器封装可复现操作。"
    if adapter == "model_runtime_or_hub_adapter":
        return "核验模型权重/推理端点、资源需求和许可；定义受限推理 MCP 工具，避免把仓库链接当 API。"
    if adapter in {"standards_adapter", "documentation_adapter"}:
        return "核验标准/文档可下载格式与许可；实现解析/检索工具并返回版本、章节和来源定位。"
    if adapter == "sparql_adapter":
        return "核验公开 SPARQL/RDF endpoint、查询限制和来源；实现只读查询及结果规模限制。"
    if access in {"web_portal", "documentation", "standards_portal"}:
        return "先确认官方机器接口或许可允许的下载方式；没有明确授权/接口时仅保留人工链接，不做网页抓取。"
    return "人工核验实际可调用入口、鉴权、许可、数据结构与维护状态，再决定 MCP 适配器。"


def build_assessment(
    registry: list[dict[str, Any]],
    mappings: list[dict[str, str]],
    classifications: list[dict[str, str]],
    onboarding: list[dict[str, str]],
    url_audits: list[dict[str, str]],
    now: datetime | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Join independently maintained evidence onto every registry row."""
    now = now or datetime.now(timezone.utc)
    mappings_by_key: dict[tuple[str, str, str], list[dict[str, str]]] = defaultdict(list)
    classifications_by_key: dict[tuple[str, str, str], list[dict[str, str]]] = defaultdict(list)
    audits_by_id: dict[str, list[dict[str, str]]] = defaultdict(list)
    onboarding_by_key: dict[str, list[dict[str, str]]] = defaultdict(list)

    for row in mappings:
        key = _mapping_key(row["资源/工具名称"], row["一级域代码"], row["二级模块代码"])
        mappings_by_key[key].append(row)
    for row in onboarding:
        onboarding_by_key[row.get("resource_key", "")].append(row)
    for row in classifications:
        classifications_by_key[
            _mapping_key(row["resource_name"], row["domain_code"], row["module_code"])
        ].append(row)
    for row in url_audits:
        audits_by_id[row["resource_id"]].append(row)

    results = []
    for resource in registry:
        key = _mapping_key(
            resource["resource_name"], resource["domain_code"], resource["module_code"]
        )
        mapping_matches = mappings_by_key.get(key, [])
        classification_matches = classifications_by_key.get(key, [])
        audit_matches = audits_by_id.get(resource["resource_id"], [])
        onboarding_matches = (
            onboarding_by_key.get(mapping_matches[0].get("resource_key", ""), [])
            if len(mapping_matches) == 1
            else []
        )
        if (
            len(mapping_matches) != 1
            or len(classification_matches) != 1
            or len(onboarding_matches) != 1
            or len(audit_matches) != 1
        ):
            raise RuntimeError(
                f"Resource join is not one-to-one for {resource['resource_id']} "
                f"({resource['resource_name']}): mappings={len(mapping_matches)}, "
                f"classifications={len(classification_matches)}, "
                f"onboarding={len(onboarding_matches)}, URL audits={len(audit_matches)}."
            )

        mapping = mapping_matches[0]
        onboarding_entry = onboarding_matches[0]
        classification = classification_matches[0]
        audit = audit_matches[0]
        capability_id = mapping.get("健康业务能力ID", "")
        domain_id, domain_name = _domain_for_capability(capability_id)
        live_tool = LIVE_RESOURCE_ADAPTERS.get(resource["resource_name"], "")
        audit_time = datetime.fromisoformat(audit["checked_at"])
        is_stale = (now - audit_time).total_seconds() > 24 * 60 * 60
        adapter_status = "partial_live_adapter" if live_tool else "registry_metadata_only"

        results.append(
            {
                "resource_id": resource["resource_id"],
                "resource_key": mapping["resource_key"],
                "resource_name": resource["resource_name"],
                "domain_code": resource["domain_code"],
                "domain_name": resource["domain_name"],
                "module_code": resource["module_code"],
                "module_name": resource["module_name"],
                "capability_id": capability_id,
                "mcp_domain_id": domain_id,
                "mcp_domain_name": domain_name,
                "recommended_mcp": mapping.get("建议归属MCP Server", ""),
                "resource_category": classification.get("resource_category", ""),
                "resource_type": classification.get("resource_type", ""),
                "asset_category": resource.get("asset_category", ""),
                "function_description": resource.get("function_description", ""),
                "tech_stack": resource.get("tech_stack", ""),
                "original_license": resource.get("original_license", ""),
                "access_method": classification.get("access_method", ""),
                "adapter_type": classification.get("adapter_type", ""),
                "auth_type": classification.get("auth_type", ""),
                "license": classification.get("license", ""),
                "priority": onboarding_entry.get("建设优先级", mapping.get("建设优先级", "")),
                "classification_confidence": classification.get(
                    "classification_confidence", ""
                ),
                "source_url": resource.get("source_url", ""),
                "url_audit_status": audit.get("url_status", ""),
                "url_audit_http_status": audit.get("http_status", ""),
                "url_audit_checked_at": audit.get("checked_at", ""),
                "url_audit_is_stale": is_stale,
                "registry_metadata_searchable_via_mcp": True,
                "underlying_resource_api_connected_via_mcp": bool(live_tool),
                "mcp_adapter_status": adapter_status,
                "implemented_tool": live_tool,
                "recommended_next_step": _integration_recommendation(
                    classification, audit.get("url_status", "")
                ),
                "model_answer_gain_status": "not_measured",
            }
        )

    status_counts = Counter(row["url_audit_status"] for row in results)
    adapter_counts = Counter(row["adapter_type"] for row in results)
    priority_counts = Counter(row["priority"] for row in results)
    readiness_counts = Counter(row["mcp_adapter_status"] for row in results)
    domain_counts = Counter(row["mcp_domain_id"] for row in results)
    summary = {
        "generated_at": now.isoformat(),
        "resource_count": len(results),
        "unique_resource_ids": len({row["resource_id"] for row in results}),
        "url_audit_status_counts": dict(status_counts),
        "url_audit_is_stale_count": sum(row["url_audit_is_stale"] for row in results),
        "priority_counts": dict(priority_counts),
        "adapter_type_counts": dict(adapter_counts),
        "mcp_adapter_status_counts": dict(readiness_counts),
        "resources_by_mcp_domain": dict(domain_counts),
        "model_answer_gain_measured_count": 0,
        "existing_live_data_tools": [
            "search_literature (Europe PMC; not matched to a resource.xlsx row)",
            "search_clinical_trials (ClinicalTrials.gov; not matched to a resource.xlsx row)",
            "get_world_bank_indicator (partial mapping to World Bank Open Data and Population Estimates)",
        ],
        "limitations": [
            "HTTP reachability only checks the registered landing URL; it does not prove a machine API, usable credentials, permitted access, or usable data.",
            "All 619 rows can be searched in the metadata registry MCP, but this does not call the underlying software, dataset, model, or service.",
            "Only World Bank Open Data and Population Estimates are presently associated with an implemented data-source MCP adapter; this association is partial and does not cover every resource function.",
            "Model-answer gain has not been measured per resource in this inventory report; a separate controlled baseline-versus-MCP benchmark is required.",
        ],
    }
    return results, summary


def _atomic_write(path: Path, writer) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8-sig",
            newline="",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as file:
            temporary_path = Path(file.name)
            writer(file)
        os.replace(temporary_path, path)
    finally:
        if temporary_path and temporary_path.exists():
            temporary_path.unlink()


def write_reports(
    rows: list[dict[str, Any]], summary: dict[str, Any], csv_path: Path, json_path: Path
) -> None:
    def write_csv(file) -> None:
        writer = csv.DictWriter(file, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)

    _atomic_write(csv_path, write_csv)
    _atomic_write(
        json_path,
        lambda file: json.dump(
            {"summary": summary, "resources": rows},
            file,
            ensure_ascii=False,
            indent=2,
        ),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url-audit", type=Path, default=URL_AUDIT_REPORT)
    parser.add_argument("--output-prefix", default="resource_callability")
    args = parser.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    print("[ASSESS] Loading registry and 619-resource mapping...", flush=True)
    registry = _read_registry()
    mappings = list(reflection_rows())
    classifications = _read_csv(CLASSIFICATION_REPORT)
    onboarding = _read_csv(ONBOARDING_REPORT)
    url_audits = _read_csv(args.url_audit)
    print(
        f"[ASSESS] Joining {len(registry)} registry rows to capability, adapter, "
        f"and URL-audit evidence...",
        flush=True,
    )
    rows, summary = build_assessment(
        registry, mappings, classifications, onboarding, url_audits
    )
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    csv_path = REPORT_DIR / f"{args.output_prefix}_{stamp}.csv"
    json_path = REPORT_DIR / f"{args.output_prefix}_{stamp}.json"
    write_reports(rows, summary, csv_path, json_path)
    print(
        f"[DONE] Assessed {len(rows)}/{len(registry)} unique resources; "
        f"metadata-searchable={sum(row['registry_metadata_searchable_via_mcp'] for row in rows)}, "
        f"partial-live-adapter={sum(row['mcp_adapter_status'] == 'partial_live_adapter' for row in rows)}, "
        f"model-gain-measured=0. Reports: {csv_path} and {json_path}",
        flush=True,
    )


if __name__ == "__main__":
    main()
