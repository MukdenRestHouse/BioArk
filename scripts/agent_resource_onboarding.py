"""Use the local Ollama model to triage resources for MCP connector onboarding.

The agent produces reviewable proposals, not executable connectors. API access,
licensing, credentials, and generated implementation code must be verified
before a proposal is enabled.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import tempfile
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx


PROJECT_ROOT = Path(__file__).resolve().parents[1]
REPORT_DIR = PROJECT_ROOT / "reports"
DEFAULT_INPUT = REPORT_DIR / "resource_callability_20261118_095305.json"
DECISIONS = {"candidate", "investigate", "defer"}
ADAPTER_STRATEGIES = {
    "rest_api",
    "dataset",
    "sdk_cli",
    "model_inference",
    "sparql",
    "document_search",
    "manual_link",
    "unknown",
}

ASSESSMENT_SCHEMA = {
    "type": "object",
    "required": ["assessments"],
    "properties": {
        "assessments": {
            "type": "array",
            "items": {
                "type": "object",
                "required": [
                    "resource_id",
                    "decision",
                    "priority",
                    "fit_score",
                    "adapter_strategy",
                    "connector_group",
                    "connector_name",
                    "tool_proposals",
                    "evidence_gaps",
                    "rationale",
                    "confidence",
                ],
                "properties": {
                    "resource_id": {"type": "string"},
                    "decision": {"type": "string", "enum": sorted(DECISIONS)},
                    "priority": {"type": "integer", "minimum": 0, "maximum": 3},
                    "fit_score": {"type": "integer", "minimum": 0, "maximum": 100},
                    "adapter_strategy": {
                        "type": "string",
                        "enum": sorted(ADAPTER_STRATEGIES),
                    },
                    "connector_group": {"type": "string"},
                    "connector_name": {"type": "string"},
                    "tool_proposals": {
                        "type": "array",
                        "maxItems": 4,
                        "items": {
                            "type": "object",
                            "required": ["name", "purpose"],
                            "properties": {
                                "name": {
                                    "type": "string",
                                    "pattern": "^[a-z][a-z0-9_]{1,63}$",
                                },
                                "purpose": {"type": "string"},
                            },
                        },
                    },
                    "evidence_gaps": {
                        "type": "array",
                        "items": {"type": "string"},
                    },
                    "rationale": {"type": "string"},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                },
            },
        }
    },
}


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as file:
            temporary_path = Path(file.name)
            json.dump(payload, file, ensure_ascii=False, indent=2)
            file.write("\n")
        os.replace(temporary_path, path)
    finally:
        if temporary_path and temporary_path.exists():
            temporary_path.unlink()


def _load_resource_rows(path: Path) -> list[dict[str, Any]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as exc:
        raise RuntimeError(f"Resource assessment report not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"Invalid resource assessment JSON: {exc}") from exc

    resources = payload.get("resources")
    if not isinstance(resources, list) or not resources:
        raise RuntimeError(f"Assessment report has no resource rows: {path}")
    resource_ids = [row.get("resource_id") for row in resources if isinstance(row, dict)]
    if len(resource_ids) != len(resources) or any(not item for item in resource_ids):
        raise RuntimeError("Every resource row must be an object with a resource_id.")
    if len(set(resource_ids)) != len(resource_ids):
        raise RuntimeError("Resource assessment contains duplicate resource_id values.")
    return resources


def _prompt_resource(resource: dict[str, Any]) -> dict[str, Any]:
    fields = (
        "resource_id",
        "resource_name",
        "domain_name",
        "module_name",
        "capability_id",
        "mcp_domain_id",
        "recommended_mcp",
        "resource_category",
        "resource_type",
        "asset_category",
        "function_description",
        "tech_stack",
        "access_method",
        "adapter_type",
        "auth_type",
        "license",
        "original_license",
        "priority",
        "classification_confidence",
        "source_url",
        "url_audit_status",
        "url_audit_http_status",
        "url_audit_is_stale",
        "underlying_resource_api_connected_via_mcp",
        "implemented_tool",
        "recommended_next_step",
    )
    return {field: resource.get(field) for field in fields}


def _validate_assessments(
    assessments: Any, expected_ids: set[str]
) -> list[dict[str, Any]]:
    if not isinstance(assessments, list):
        raise ValueError("Agent response must contain an assessments array.")
    received_ids: list[str] = []
    for item in assessments:
        if not isinstance(item, dict):
            raise ValueError("Every agent assessment must be an object.")
        resource_id = item.get("resource_id")
        if not isinstance(resource_id, str):
            raise ValueError("Agent assessment is missing a string resource_id.")
        received_ids.append(resource_id)
        if item.get("decision") not in DECISIONS:
            raise ValueError(f"{resource_id}: unsupported decision.")
        if item.get("adapter_strategy") not in ADAPTER_STRATEGIES:
            raise ValueError(f"{resource_id}: unsupported adapter strategy.")
        if (
            not isinstance(item.get("priority"), int)
            or not 0 <= item["priority"] <= 3
            or not isinstance(item.get("fit_score"), int)
            or not 0 <= item["fit_score"] <= 100
        ):
            raise ValueError(f"{resource_id}: priority or fit_score is out of range.")
        confidence = item.get("confidence")
        if (
            not isinstance(confidence, (int, float))
            or isinstance(confidence, bool)
            or not 0 <= confidence <= 1
        ):
            raise ValueError(f"{resource_id}: confidence must be between 0 and 1.")
        group = item.get("connector_group")
        if not isinstance(group, str) or (
            group and not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", group)
        ):
            raise ValueError(f"{resource_id}: connector_group must be a lowercase slug.")
        if item["decision"] == "candidate" and not group:
            raise ValueError(f"{resource_id}: candidate needs a connector_group.")
        if not isinstance(item.get("connector_name"), str):
            raise ValueError(f"{resource_id}: connector_name must be a string.")
        if not isinstance(item.get("rationale"), str) or not item["rationale"].strip():
            raise ValueError(f"{resource_id}: rationale must not be empty.")
        if not isinstance(item.get("evidence_gaps"), list) or not all(
            isinstance(gap, str) for gap in item["evidence_gaps"]
        ):
            raise ValueError(f"{resource_id}: evidence_gaps must be a string array.")
        tools = item.get("tool_proposals")
        if not isinstance(tools, list) or len(tools) > 4:
            raise ValueError(f"{resource_id}: tool_proposals must contain at most 4 tools.")
        for tool in tools:
            if (
                not isinstance(tool, dict)
                or not isinstance(tool.get("name"), str)
                or not re.fullmatch(r"[a-z][a-z0-9_]{1,63}", tool["name"])
                or not isinstance(tool.get("purpose"), str)
                or not tool["purpose"].strip()
            ):
                raise ValueError(f"{resource_id}: invalid proposed MCP tool.")
        agent_decision = item["decision"]
        adjustments = []
        if item["decision"] == "candidate" and (
            item["adapter_strategy"] in {"manual_link", "unknown"}
            or item["fit_score"] == 0
            or not tools
        ):
            adjustments.append(
                "Downgraded from candidate: requires a machine-access strategy, "
                "nonzero fit score, and at least one proposed tool."
            )
            item["decision"] = "investigate"
        item["agent_decision"] = agent_decision
        item["quality_gate_adjustments"] = adjustments

    if len(received_ids) != len(set(received_ids)):
        raise ValueError("Agent returned duplicate resource assessments.")
    if set(received_ids) != expected_ids:
        missing = sorted(expected_ids - set(received_ids))
        unexpected = sorted(set(received_ids) - expected_ids)
        raise ValueError(
            f"Agent response resource IDs mismatch; missing={missing}, unexpected={unexpected}."
        )
    return assessments


async def assess_batch(
    resources: list[dict[str, Any]],
    model: str,
    ollama_url: str,
) -> list[dict[str, Any]]:
    expected_ids = {row["resource_id"] for row in resources}
    system_prompt = (
        "你是 MCP 资源接入评估 Agent。你要根据输入的资源登记信息，决定哪些值得进入"
        "MCP 连接器建设候选，而不是假定每个资源都应该接入。请逐个覆盖输入中的 resource_id，"
        "不要遗漏或新增。candidate 仅表示输入证据已显示具体机器接口/可调用 SDK，值得进入连接器设计阶段；"
        "investigate 表示资源有潜在价值但接口、许可或访问方式尚不明确；"
        "defer 表示当前价值低、重复、难以机器调用或有明显障碍。candidate 不表示接口已验证或已连接；"
        "评估时考虑对生命科学/公共卫生智能体的价值、数据可机器访问性、许可/认证风险、维护成本、"
        "资源优先级及已有连接器复用可能性。不要把 URL 可访问等同于 API 存在。"
        "仅有网页入口、GitHub 仓库或模型/数据集下载页时，不能算作机器接口证据；"
        "缺少官方 API/SDK/数据下载接口证据时必须选 investigate，而不是 candidate。"
        "不要编造 API endpoint、文档地址、认证方式或能力。candidate 必须给出至少一个具体只读工具草案，"
        "且 adapter_strategy 不能是 manual_link 或 unknown；无法满足时选 investigate。"
        "工具草案名称使用 search_/get_/list_/lookup_/fetch_ 等动作开头。"
        "connector_group 应标识具体供应商/项目/API，不得仅复制推荐 MCP Server、领域或一级域；"
        "只有确认是同一服务/API 才可合并。无法确认分组时选 investigate。"
        "priority 使用 0（最高）至 3（最低），fit_score 和 confidence 需保守。"
        "所有结果都只是待人工核实的建议，不得声称已生成、测试或启用连接器。"
    )
    user_prompt = json.dumps(
        {"resources": [_prompt_resource(row) for row in resources]},
        ensure_ascii=False,
    )
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    async with httpx.AsyncClient(timeout=180, trust_env=False) as client:
        for attempt in range(2):
            request = {
                "model": model,
                "stream": False,
                "think": False,
                "format": ASSESSMENT_SCHEMA,
                "options": {"temperature": 0},
                "messages": messages,
            }
            try:
                response = await client.post(
                    f"{ollama_url.rstrip('/')}/api/chat",
                    json=request,
                )
                response.raise_for_status()
            except httpx.HTTPError as exc:
                raise RuntimeError(f"Ollama resource evaluation request failed: {exc}") from exc
            try:
                content = response.json()["message"]["content"]
                result = json.loads(content)
            except (ValueError, KeyError, TypeError) as exc:
                raise RuntimeError(f"Ollama returned an invalid structured response: {exc}") from exc
            try:
                return _validate_assessments(result.get("assessments"), expected_ids)
            except ValueError as exc:
                if attempt:
                    raise RuntimeError(
                        f"Ollama assessment remained invalid after one correction: {exc}"
                    ) from exc
                messages.extend(
                    [
                        {"role": "assistant", "content": content},
                        {
                            "role": "user",
                            "content": (
                                "你的结果未通过校验："
                                f"{exc}\n请按前述规则修正全部结果，保留并且只使用这些 resource_id："
                                f"{sorted(expected_ids)}。"
                                "特别注意：缺乏具体机器接口证据、adapter_strategy 为 manual_link/unknown、"
                                "fit_score 为 0 或没有具体工具草案时，decision 必须改为 investigate，"
                                "不可标记 candidate。只返回符合原 JSON Schema 的完整 JSON。"
                            ),
                        },
                    ]
                )
    raise RuntimeError("Ollama evaluation retry did not return a result.")


def _build_connector_proposals(
    resources_by_id: dict[str, dict[str, Any]],
    assessments: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for assessment in assessments:
        if assessment["decision"] == "candidate":
            grouped[assessment["connector_group"]].append(assessment)

    proposals = []
    for group, items in sorted(grouped.items()):
        resource_ids = sorted(item["resource_id"] for item in items)
        source_urls = sorted(
            {
                str(resources_by_id[item["resource_id"]].get("source_url", ""))
                for item in items
                if resources_by_id[item["resource_id"]].get("source_url")
            }
        )
        tools_by_name = {
            tool["name"]: tool["purpose"]
            for item in items
            for tool in item["tool_proposals"]
        }
        proposals.append(
            {
                "connector_group": group,
                "connector_name": items[0]["connector_name"],
                "resource_ids": resource_ids,
                "resource_count": len(resource_ids),
                "adapter_strategies": sorted({item["adapter_strategy"] for item in items}),
                "source_urls_to_verify": source_urls,
                "proposed_tools": [
                    {"name": name, "purpose": purpose}
                    for name, purpose in sorted(tools_by_name.items())
                ],
                "review_status": "pending_evidence_and_human_approval",
                "required_checks": [
                    "Verify official API/SDK or downloadable data interface from primary documentation.",
                    "Verify license, authentication, rate limits, and permitted automated use.",
                    "Implement a least-privilege connector with bounded inputs and provenance.",
                    "Run connector contract tests and a baseline-versus-MCP answer-gain evaluation.",
                ],
            }
        )
    return proposals


async def run_assessment(
    resources: list[dict[str, Any]],
    *,
    model: str,
    ollama_url: str,
    batch_size: int,
    checkpoint_path: Path,
    max_batches: int | None = None,
    output=sys.stdout,
) -> tuple[list[dict[str, Any]], bool]:
    resource_ids = [row["resource_id"] for row in resources]
    expected_ids = set(resource_ids)
    completed: dict[str, dict[str, Any]] = {}
    if checkpoint_path.exists():
        checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
        if checkpoint.get("resource_ids") != resource_ids:
            raise RuntimeError("Checkpoint does not match the current resource report.")
        if checkpoint.get("model") != model:
            raise RuntimeError("Checkpoint model differs from the requested model.")
        for item in checkpoint.get("assessments", []):
            completed[item["resource_id"]] = item
        print(
            f"[RESUME] Loaded {len(completed)}/{len(resources)} completed resource decisions.",
            file=output,
            flush=True,
        )

    pending = [row for row in resources if row["resource_id"] not in completed]
    total_batches = (len(pending) + batch_size - 1) // batch_size
    started_at = time.monotonic()
    batch_count = 0
    for offset in range(0, len(pending), batch_size):
        batch = pending[offset : offset + batch_size]
        batch_started = time.monotonic()
        assessed = await assess_batch(batch, model, ollama_url)
        completed.update({item["resource_id"]: item for item in assessed})
        adjusted = sum(bool(item["quality_gate_adjustments"]) for item in assessed)
        batch_count += 1
        elapsed = time.monotonic() - started_at
        average = elapsed / batch_count
        remaining = max(total_batches - batch_count, 0)
        _atomic_write_json(
            checkpoint_path,
            {
                "generated_at": datetime.now(timezone.utc).isoformat(),
                "model": model,
                "resource_ids": resource_ids,
                "assessments": [completed[key] for key in resource_ids if key in completed],
            },
        )
        print(
            f"[PROGRESS] batch {batch_count}/{total_batches}; "
            f"resources {len(completed)}/{len(resources)}; "
            f"batch={time.monotonic() - batch_started:.1f}s; elapsed={elapsed:.1f}s; "
            f"estimated remaining={average * remaining:.1f}s; quality-gate-adjusted={adjusted}",
            file=output,
            flush=True,
        )
        if max_batches is not None and batch_count >= max_batches:
            break

    assessments = [completed[key] for key in resource_ids if key in completed]
    return assessments, {item["resource_id"] for item in assessments} == expected_ids


def _default_input_report() -> Path:
    reports = sorted(
        REPORT_DIR.glob("resource_callability_*.json"),
        key=lambda path: path.stat().st_mtime,
    )
    if reports:
        return reports[-1]
    return DEFAULT_INPUT


async def _main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=None, help="resource_callability JSON report")
    parser.add_argument("--output", type=Path, default=None, help="proposal report JSON path")
    parser.add_argument("--batch-size", type=int, default=10)
    parser.add_argument("--max-batches", type=int, help="process only this many batches, for a trial run")
    parser.add_argument("--model", default=os.getenv("GLOBALBRAIN_OLLAMA_MODEL", "qwen3.5:9b"))
    parser.add_argument(
        "--ollama-url",
        default=os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434"),
    )
    args = parser.parse_args()
    if args.batch_size < 1:
        parser.error("--batch-size must be at least 1")
    if args.max_batches is not None and args.max_batches < 1:
        parser.error("--max-batches must be at least 1")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    input_path = args.input or _default_input_report()
    output_path = args.output or (
        REPORT_DIR
        / f"agent_resource_onboarding_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    )
    checkpoint_path = output_path.with_name(f"{output_path.stem}.progress.json")
    resources = _load_resource_rows(input_path)
    print(
        f"[START] Agent triage for {len(resources)} resources; model={args.model}; "
        f"batch_size={args.batch_size}; input={input_path}",
        flush=True,
    )
    assessments, complete = await run_assessment(
        resources,
        model=args.model,
        ollama_url=args.ollama_url,
        batch_size=args.batch_size,
        checkpoint_path=checkpoint_path,
        max_batches=args.max_batches,
    )
    resources_by_id = {row["resource_id"]: row for row in resources}
    proposals = _build_connector_proposals(resources_by_id, assessments)
    decision_counts = Counter(item["decision"] for item in assessments)
    agent_decision_counts = Counter(item["agent_decision"] for item in assessments)
    quality_gate_adjustment_count = sum(
        bool(item["quality_gate_adjustments"]) for item in assessments
    )
    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "model": args.model,
        "source_report": str(input_path),
        "resource_count": len(resources),
        "assessed_count": len(assessments),
        "complete": complete,
        "decision_counts": dict(decision_counts),
        "agent_decision_counts": dict(agent_decision_counts),
        "quality_gate_adjustment_count": quality_gate_adjustment_count,
        "connector_proposal_count": len(proposals),
        "connector_proposals": proposals,
        "limitations": [
            "Agent recommendations are triage proposals based on the input report, not independent verification of APIs or licenses.",
            "No connector code is executed or enabled by this workflow.",
            "Only proposals passing documentation, access, licensing, implementation, and answer-gain checks should be deployed.",
        ],
    }
    _atomic_write_json(
        output_path,
        {"summary": summary, "assessments": assessments},
    )
    if complete and checkpoint_path.exists():
        checkpoint_path.unlink()
    print(
        f"[{'DONE' if complete else 'PAUSED'}] assessed={len(assessments)}/{len(resources)}; "
        f"decisions={dict(decision_counts)}; "
        f"quality-gate-adjusted={quality_gate_adjustment_count}; "
        f"connector proposals={len(proposals)}; "
        f"report={output_path}"
        + ("" if complete else f"; resume checkpoint={checkpoint_path}"),
        flush=True,
    )


if __name__ == "__main__":
    asyncio.run(_main())
