"""Compare local Qwen answers with and without the existing live MCP sources."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import web_gateway


CASES = (
    {
        "id": "europe-pmc",
        "source": "Europe PMC",
        "domain": "research-drug-discovery",
        "tool": "search_literature",
        "prompt": (
            "请通过 Europe PMC 检索近年 semaglutide 与 obesity/weight loss 相关的"
            "系统综述或随机对照研究。列出最多 3 条题名、年份和 PMID/DOI，并简要"
            "概括检索结果；请注明来源和检索时间，不要超出检索结果作医学建议。"
        ),
    },
    {
        "id": "clinicaltrials",
        "source": "ClinicalTrials.gov",
        "domain": "clinical-omics",
        "tool": "search_clinical_trials",
        "prompt": (
            "请在 ClinicalTrials.gov 检索 semaglutide 与成人肥胖相关的临床试验，"
            "列出最多 3 项的 NCT 编号、标题、当前状态和研究类型，并注明来源及检索时间。"
        ),
    },
    {
        "id": "world-bank",
        "source": "World Bank",
        "domain": "public-environmental-health",
        "tool": "get_world_bank_indicator",
        "prompt": (
            "请查询 World Bank API 中中国（CHN）的 SP.POP.TOTL 人口指标，"
            "查询范围限定为 2020:2025，列出返回的各年份及对应数值，"
            "并注明数据来源和检索时间。"
        ),
    },
)


def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(payload, ensure_ascii=False, indent=2)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", newline="\n", dir=path.parent, delete=False
    ) as file:
        file.write(encoded)
        temp_path = Path(file.name)
    os.replace(temp_path, path)


def _content_objects(tool_results: list[dict[str, Any]]) -> list[Any]:
    objects = []
    for call in tool_results:
        for item in call.get("content", []):
            value = item.get("value") if isinstance(item, dict) else None
            if isinstance(value, (dict, list)):
                objects.append(value)
            elif isinstance(value, str):
                try:
                    objects.append(json.loads(value))
                except json.JSONDecodeError:
                    continue
    return objects


def _evidence_markers(case_id: str, tool_results: list[dict[str, Any]]) -> list[str]:
    markers: set[str] = set()
    for value in _content_objects(tool_results):
        rendered = json.dumps(value, ensure_ascii=False)
        if case_id == "europe-pmc":
            markers.update(re.findall(r'"pmid"\s*:\s*"?(\d+)"?', rendered))
            markers.update(re.findall(r'"doi"\s*:\s*"([^"]+)"', rendered))
        elif case_id == "clinicaltrials":
            markers.update(re.findall(r'"nctId"\s*:\s*"([^"]+)"', rendered))
        elif case_id == "world-bank":
            for year, number in re.findall(
                r'"date"\s*:\s*"([^"]+)"\s*,\s*"value"\s*:\s*([\d.eE+-]+)',
                rendered,
            ):
                markers.add(year)
                markers.add(number)
    return sorted(markers)


def _has_source_rows(tool_results: list[dict[str, Any]]) -> bool:
    return any(
        isinstance(value, dict)
        and not value.get("error")
        and isinstance(value.get("results"), list)
        and bool(value["results"])
        for value in _content_objects(tool_results)
    )


def _matched_markers(case_id: str, markers: list[str], answer: str) -> list[str]:
    normalized_answer = answer.replace(",", "").replace("，", "")
    matched = []
    for marker in markers:
        if case_id == "world-bank" and re.fullmatch(r"\d{4}", marker):
            found = re.search(rf"(?<!\d){re.escape(marker)}(?!\d)", normalized_answer)
        else:
            found = marker in normalized_answer
        if found:
            matched.append(marker)
    return matched


async def _run_chat(
    prompt: str,
    *,
    enable_tools: bool,
    allowed_domains: set[str] | None = None,
) -> dict[str, Any]:
    return await web_gateway.ollama_chat(
        [{"role": "user", "content": prompt}],
        enable_tools=enable_tools,
        allowed_domains=allowed_domains,
        capture_tool_results=enable_tools,
    )


async def run_benchmark(
    output_path: Path,
    cases: tuple[dict[str, str], ...] = CASES,
) -> dict[str, Any]:
    started = time.monotonic()
    report: dict[str, Any] = {
        "started_at": datetime.now(timezone.utc).isoformat(),
        "status": "running",
        "model": None,
        "method": (
            "Each fixed source-specific prompt is run once without MCP tools, then once "
            "with only its source domain enabled. Tool execution and returned-data markers "
            "are recorded; this is a small integration benchmark, not a full answer-quality study."
        ),
        "cases": [],
    }

    for index, case in enumerate(cases):
        entry: dict[str, Any] = {
            "id": case["id"],
            "source": case["source"],
            "expected_tool": case["tool"],
            "prompt": case["prompt"],
            "baseline": None,
            "with_mcp": None,
        }
        report["cases"].append(entry)
        case_started = time.monotonic()
        print(
            f"[{index + 1}/{len(cases)}] {case['source']}: baseline (no tools)...",
            flush=True,
        )
        try:
            baseline = await _run_chat(case["prompt"], enable_tools=False)
            report["model"] = baseline.get("model", report["model"])
            entry["baseline"] = {
                "answer": baseline["answer"],
                "warning": baseline.get("warning"),
            }
        except Exception as exc:
            entry["baseline"] = {"error": f"{type(exc).__name__}: {exc}"}
            print(f"[ERROR] {case['source']} baseline: {exc}", flush=True)
        _atomic_write(output_path, report)

        print(
            f"[{index + 1}/{len(cases)}] {case['source']}: MCP-enhanced...",
            flush=True,
        )
        try:
            enhanced = await _run_chat(
                case["prompt"],
                enable_tools=True,
                allowed_domains={case["domain"]},
            )
            tool_calls = enhanced.get("tool_calls", [])
            successful_calls = [
                call
                for call in tool_calls
                if call.get("success") and call.get("executed")
            ]
            matching_success = any(
                call.get("tool") == case["tool"] for call in successful_calls
            )
            tool_results = enhanced.get("tool_results", [])
            source_rows_returned = _has_source_rows(tool_results)
            markers = _evidence_markers(
                case["id"], tool_results
            )
            answer = enhanced["answer"]
            matched_markers = _matched_markers(case["id"], markers, answer)
            answer_contains_marker = bool(matched_markers)
            entry["with_mcp"] = {
                "answer": answer,
                "warning": enhanced.get("warning"),
                "tool_calls": tool_calls,
                "successful_expected_tool": matching_success,
                "usable_source_data_returned": source_rows_returned,
                "returned_evidence_markers": markers,
                "matched_evidence_markers": matched_markers,
                "evidence_marker_coverage": (
                    len(matched_markers) / len(markers) if markers else 0
                ),
                "answer_contains_returned_marker": answer_contains_marker,
                "tool_results": tool_results,
            }
            if matching_success and source_rows_returned and answer_contains_marker:
                entry["mechanical_signal"] = "returned evidence marker appears in answer"
            elif matching_success and source_rows_returned:
                entry["mechanical_signal"] = (
                    "expected tool succeeded; returned evidence marker not detected in answer"
                )
            elif matching_success:
                entry["mechanical_signal"] = (
                    "tool returned no usable source rows or returned an error payload"
                )
            else:
                entry["mechanical_signal"] = "expected live tool was not successfully used"
        except Exception as exc:
            entry["with_mcp"] = {"error": f"{type(exc).__name__}: {exc}"}
            entry["mechanical_signal"] = "benchmark run failed; inspect error"
            print(f"[ERROR] {case['source']} MCP run: {exc}", flush=True)

        entry["elapsed_seconds"] = round(time.monotonic() - case_started, 1)
        _atomic_write(output_path, report)
        elapsed = time.monotonic() - started
        average = elapsed / (index + 1)
        remaining = max(0, len(cases) - index - 1)
        print(
            f"[PROGRESS] {index + 1}/{len(cases)} pairs complete; "
            f"pair={entry['elapsed_seconds']}s; elapsed={elapsed:.0f}s; "
            f"estimated remaining={average * remaining:.0f}s",
            flush=True,
        )

    report["finished_at"] = datetime.now(timezone.utc).isoformat()
    report["elapsed_seconds"] = round(time.monotonic() - started, 1)
    report["status"] = (
        "completed"
        if all(
            "answer" in (case.get("baseline") or {})
            and "answer" in (case.get("with_mcp") or {})
            for case in report["cases"]
        )
        else "completed_with_errors"
    )
    report["summary"] = {
        "case_count": len(report["cases"]),
        "baseline_success_count": sum(
            "answer" in (case.get("baseline") or {}) for case in report["cases"]
        ),
        "mcp_successful_expected_tool_count": sum(
            (case.get("with_mcp") or {}).get("successful_expected_tool", False)
            for case in report["cases"]
        ),
        "mcp_answer_contains_returned_marker_count": sum(
            (case.get("with_mcp") or {}).get("answer_contains_returned_marker", False)
            for case in report["cases"]
        ),
        "mcp_usable_source_data_returned_count": sum(
            (case.get("with_mcp") or {}).get("usable_source_data_returned", False)
            for case in report["cases"]
        ),
    }
    _atomic_write(output_path, report)
    print(
        f"[DONE] {report['summary']}; report={output_path}; "
        f"elapsed={report['elapsed_seconds']}s",
        flush=True,
    )
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output",
        type=Path,
        help="Output JSON path (defaults to a timestamped file in reports/).",
    )
    parser.add_argument(
        "--case",
        choices=[case["id"] for case in CASES],
        help="Run only one source, for a targeted re-check.",
    )
    args = parser.parse_args()
    output_path = args.output or (
        PROJECT_ROOT
        / "reports"
        / f"mcp_answer_gain_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    )
    selected_cases = tuple(
        case for case in CASES if args.case is None or case["id"] == args.case
    )
    asyncio.run(run_benchmark(output_path, selected_cases))


if __name__ == "__main__":
    main()
